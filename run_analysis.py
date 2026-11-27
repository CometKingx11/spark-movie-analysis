import argparse
import csv
import hashlib
import json
import math
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from db import import_ranking
from run_popular_movies import ROOT, new_run_id, read_result, run_spark, verify_ranking


JOB = ROOT / "spark_jobs" / "analysis.py"


def validate_metrics(metrics, reference):
    # 在本机用 CSV 和 Python 重算可核对指标，UTC 分箱与高分榜的样本门槛需与 Spark 口径一致。
    with (reference / "movies.csv").open(encoding="utf-8-sig", newline="") as source:
        movies = list(csv.DictReader(source))
    with (reference / "ratings.csv").open(encoding="utf-8-sig", newline="") as source:
        ratings = list(csv.DictReader(source))
    expected_distribution = Counter(float(row["rating"]) for row in ratings)
    actual_distribution = {row["rating"]: row["count"] for row in metrics["rating_distribution"]}
    users = Counter(int(row["userId"]) for row in ratings)
    genres = Counter(genre for movie in movies for genre in set(movie["genres"].split("|")))
    rating_count = Counter(int(row["movieId"]) for row in ratings)
    rating_sum = Counter()
    heatmap = Counter()
    monthly = Counter()
    for row in ratings:
        rating_sum[int(row["movieId"])] += float(row["rating"])
        time = datetime.fromtimestamp(int(row["timestamp"]), tz=timezone.utc)
        heatmap[(time.weekday(), time.hour)] += 1
        monthly[time.strftime("%Y-%m")] += 1
    high_rated = sorted(
        (movie for movie, count in rating_count.items() if count >= 50),
        key=lambda movie: (-rating_sum[movie] / rating_count[movie], -rating_count[movie], movie),
    )[:10]
    with (reference / "tags.csv").open(encoding="utf-8-sig", newline="") as source:
        tags = {(row["userId"], row["movieId"], " ".join(row["tag"].lower().split()), row["timestamp"])
                for row in csv.DictReader(source) if row["tag"].strip()}
    top_tags = sorted(Counter(row[2] for row in tags).items(), key=lambda item: (-item[1], item[0]))[:50]
    if (
        expected_distribution != actual_distribution
        or {row["userId"]: row["rating_count"] for row in metrics["user_behavior"]} != users
        or {(row["weekday"], row["hour"]): row["count"] for row in metrics["rating_time"]["heatmap"]} != heatmap
        or [(row["month"], row["count"]) for row in metrics["rating_time"]["monthly"]] != sorted(monthly.items())
        or sum(row["movie_count"] for row in metrics["years"]) + metrics["overview"]["unknown_year"] != len(movies)
        or {row["genre"]: row["movie_count"] for row in metrics["genres"]} != genres
        or [row["movieId"] for row in metrics["high_rated"]] != high_rated
        or [(row["tag"], row["count"]) for row in metrics["tags"]] != top_tags
        or metrics["overview"]["movies"] != len(movies)
        or metrics["overview"]["ratings"] != len(ratings)
        or metrics["overview"]["users"] != len(users)
    ):
        raise ValueError("Statistics do not reconcile with the Windows reference CSV files.")


def validate_user_analysis(metrics):
    correlations = metrics["correlations"]
    expected = {
        "user_activity": metrics["overview"]["users"],
        "movie_tags_all": metrics["overview"]["rated_movies"],
    }
    for name, count in expected.items():
        if correlations[name]["sample_size"] != count:
            raise ValueError(f"Unexpected correlation sample size for {name}.")
    for group in correlations.values():
        if group["sample_size"] != len(group["points"]):
            raise ValueError("Correlation sample size and scatter data differ.")
        for name in ("spearman", "pearson"):
            if not -1.0000001 <= group[name] <= 1.0000001:
                raise ValueError(f"Invalid {name} coefficient.")

    # 分群明细必须完整覆盖用户，各组人数要与汇总及预定的 K、种子实验组合一致。
    clustering = metrics["clustering"]
    users = {row["userId"] for row in metrics["user_behavior"]}
    assignments = clustering["assignments"]
    if (
        len(assignments) != len(users)
        or {row["userId"] for row in assignments} != users
        or Counter(row["group"] for row in assignments) !=
            {row["group"]: row["users"] for row in clustering["groups"]}
        or clustering["selected_k"] != len(clustering["groups"])
        or {(row["k"], row["seed"]) for row in clustering["experiments"]} !=
            {(k, seed) for k in range(2, 7) for seed in (42, 43)}
    ):
        raise ValueError("Clustering does not reconcile with the user population or experiment grid.")


def validate_recommendations(metrics, reference):
    # 原始用户与电影组合是历史排除的依据，每个已知用户必须恰好有五部不同的未评分电影。
    with (reference / "ratings.csv").open(encoding="utf-8-sig", newline="") as source:
        seen = {(int(row["userId"]), int(row["movieId"])) for row in csv.DictReader(source)}
    catalog = {row["movieId"]: row for row in metrics["catalog"]}
    recommendations = metrics["recommendations"]
    users = {str(user) for user, _ in seen}
    if (
        users != recommendations.keys()
        or len(catalog) != metrics["overview"]["movies"]
        or sum(bool(row.get("title_zh")) for row in catalog.values()) != metrics["overview"]["translated_movies"]
    ):
        raise ValueError("The catalog or recommendation population does not match the source.")
    # 展示用的推荐必须满足批次声明的最小评分次数门槛（旧批次没有该字段，跳过此检查）。
    minimum = metrics["als"].get("display_min_rating_count")
    for user, rows in recommendations.items():
        if len(rows) != 5 or len({row["movieId"] for row in rows}) != 5:
            raise ValueError(f"Expected five unique recommendations for user {user}.")
        if [row["rank"] for row in rows] != list(range(1, 6)):
            raise ValueError(f"Unexpected recommendation ranks for user {user}.")
        for row in rows:
            movie = catalog[row["movieId"]]
            if (
                (int(user), row["movieId"]) in seen
                or (minimum is not None and movie["rating_count"] < minimum)
                or row["title"] != movie["title"]
                or row.get("title_zh") != movie.get("title_zh")
                or ("rating_count" in row and (row["rating_count"], row["genres"]) != (movie["rating_count"], movie["genres"]))
                or not math.isfinite(row["prediction"])
                or not 0.5 <= row["display_rating"] <= 5.0
            ):
                raise ValueError(f"Invalid recommendation for user {user}.")

    experiment = metrics["als"]
    counts = experiment["split_counts"]
    if sum(counts.values()) != len(seen) or any(count <= 0 for count in counts.values()):
        raise ValueError("The ALS split does not reconcile with the user–movie population.")
    for row, split in [(row, "validation") for row in experiment["validation"]] + [(experiment["test"], "test")]:
        if (
            not 0 < row["predicted"] <= row["total"] == counts[split]
            or not math.isclose(row["coverage"], row["predicted"] / row["total"])
            or any(not math.isfinite(row[key]) or row[key] < 0
                   for key in ("rmse", "mae", "baseline_rmse", "baseline_mae"))
        ):
            raise ValueError(f"Invalid ALS experiment metrics for {split}.")

    ranking = experiment.get("ranking")
    if ranking is not None:
        methods = ranking["methods"]
        names = [row["method"] for row in methods]
        # 早期批次只有三种方法；引入置信度收缩之后才是四种。两种布局都要能回放，
        # 否则归档批次会因为校验过严而无法重新导入。
        confidence = "als_confidence" in names
        if (
            ranking["k"] != 5
            or names != (["popularity", "als", "als_min_ratings", "als_confidence"] if confidence
                         else ["popularity", "als", "als_min_ratings"])
            or not 0 < ranking["users"] <= len(users)
            or not ranking["users"] <= ranking["targets"] <= counts["test"]
            or methods[1]["min_rating_count"] != 1
            or methods[0]["eligible_targets"] != methods[1]["eligible_targets"]
            or methods[2]["eligible_targets"] > methods[1]["eligible_targets"]
            # 门槛相同的两个变体必须覆盖同一批高分目标，只有排序方式不同。
            or (confidence and (
                methods[3]["min_rating_count"] != methods[2]["min_rating_count"]
                or methods[2].get("ranking") != "prediction"
                or methods[3].get("ranking") != "confidence"
                or methods[3]["eligible_targets"] != methods[2]["eligible_targets"]
            ))
            or any(
                not 0 <= row["recall"] <= 1
                or not 0 <= row["ndcg"] <= 1
                or not 0 <= row["eligible_targets"] <= ranking["targets"]
                or not 0 <= row["low_support"] <= row["recommended"] <= ranking["users"] * ranking["k"]
                for row in methods
            )
        ):
            raise ValueError("Invalid ALS Top 5 ranking metrics.")


def build_profiles(reference):
    """从参考 CSV 汇总单片画像与用户偏好。

    评分分布、单片标签和用户类型偏好都没有出现在 Spark 导出的指标里，但它们决定详情
    抽屉和推荐页的历史对照。这里一次性汇总成两张小表，接口按主键取一行即可，
    不必在每次请求时重扫十万条评分。
    """
    with (reference / "movies.csv").open(encoding="utf-8-sig", newline="") as source:
        movies = {int(row["movieId"]): row for row in csv.DictReader(source)}
    with (reference / "movies_zh.csv").open(encoding="utf-8-sig", newline="") as source:
        titles_zh = {int(row["movieId"]): row["titleZh"] for row in csv.DictReader(source) if row["titleZh"]}

    buckets = [round(0.5 * step, 1) for step in range(1, 11)]
    distributions = {}
    movie_counts = Counter()
    user_genres = {}
    user_genre_sum = {}
    user_ratings = {}
    with (reference / "ratings.csv").open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            user_id, movie_id, rating = int(row["userId"]), int(row["movieId"]), float(row["rating"])
            distributions.setdefault(movie_id, Counter())[rating] += 1
            movie_counts[movie_id] += 1
            user_ratings.setdefault(user_id, []).append((rating, movie_id))
            # 一部电影属于多个类型，每个类型都记一次，用来统计「最常看的类型」。
            for genre in set((movies.get(movie_id, {}).get("genres") or "").split("|")):
                if genre:
                    user_genres.setdefault(user_id, Counter())[genre] += 1
                    user_genre_sum.setdefault(user_id, Counter())[genre] += rating

    movie_tags = {}
    with (reference / "tags.csv").open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            # 与 Spark 侧一致：小写并压缩空白，避免同一标签因大小写被拆成两项。
            tag = " ".join(row["tag"].lower().split())
            if tag:
                movie_tags.setdefault(int(row["movieId"]), Counter())[tag] += 1

    movie_rows = []
    for movie_id in sorted(set(distributions) | set(movie_tags)):
        counts = distributions.get(movie_id, Counter())
        ranked_tags = sorted(movie_tags.get(movie_id, Counter()).items(), key=lambda item: (-item[1], item[0]))
        movie_rows.append({
            "movieId": movie_id,
            "distribution": [[bucket, counts.get(bucket, 0)] for bucket in buckets],
            "tags": [{"tag": tag, "count": count} for tag, count in ranked_tags[:8]],
        })

    user_rows = []
    for user_id in sorted(user_ratings):
        ratings = user_ratings[user_id]
        genres = user_genres.get(user_id, Counter())
        # 最高分并列时优先评分次数多的电影，避免把冷门一两票的片子当成代表作品。
        best = sorted(ratings, key=lambda item: (-item[0], -movie_counts[item[1]], item[1]))[:3]
        ranked_genres = sorted(genres.items(), key=lambda item: (-item[1], item[0]))
        user_rows.append({
            "userId": user_id,
            "rating_count": len(ratings),
            "average_rating": round(sum(rating for rating, _ in ratings) / len(ratings), 3),
            # 前三个给推荐页的类型胶囊，完整分布用来判断某条推荐与该用户的历史重合度。
            "genres": [
                {"genre": genre, "count": count,
                 "average_rating": round(user_genre_sum[user_id][genre] / count, 3)}
                for genre, count in ranked_genres[:3]
            ],
            "genre_stats": {
                genre: {"count": count,
                        "average_rating": round(user_genre_sum[user_id][genre] / count, 3)}
                for genre, count in ranked_genres
            },
            "movies": [
                {"movieId": movie_id, "title": movies.get(movie_id, {}).get("title", ""),
                 "title_zh": titles_zh.get(movie_id), "rating": rating,
                 "rating_count": movie_counts[movie_id]}
                for rating, movie_id in best
            ],
        })
    return {"movies": movie_rows, "users": user_rows}


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="Submit and import the MovieLens analysis batch.")
    parser.add_argument("--import-run", help="Validate and import an existing batch from artifacts.")
    parser.add_argument("--stage", default="all", choices=["stats", "users", "all"])
    args = parser.parse_args()
    reference = Path(os.environ["MOVIELENS_REFERENCE_DIR"])
    run_id = args.import_run or new_run_id("analysis")
    if not re.fullmatch(r"analysis-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}", run_id):
        parser.error("Invalid analysis batch ID.")
    artifacts = ROOT / "artifacts" / run_id
    if args.import_run is None:
        artifacts.mkdir(parents=True)
        modules = [JOB.with_name("user_analysis.py")] if args.stage in ("users", "all") else []
        if args.stage == "all":
            modules.append(JOB.with_name("recommendations.py"))
        run_spark(run_id, artifacts, job=JOB, job_args=[args.stage], job_modules=modules, capture_events=True)
    # 新提交与历史回放走同一条校验链路，后续校验范围由 Spark 清单中实际完成的阶段决定。
    manifest, ranking = verify_ranking(run_id, artifacts, reference, job=JOB)
    result_rows = read_result(artifacts / "batch" / "metrics")
    metrics = {row["metric"]: json.loads(row["payload"]) for row in result_rows}
    if len(metrics) != len(result_rows) or metrics.get("popular") != ranking:
        # Spark 单独写榜单时可能省略空值字段，补齐 title_zh 后再比较两份榜单。
        normalized = [{**row, "title_zh": row.get("title_zh")} for row in ranking]
        if len(metrics) != len(result_rows) or metrics.get("popular") != normalized:
            raise ValueError("Analysis results do not match the published ranking.")
    validate_metrics(metrics, reference)
    if manifest["stage"] in ("users", "all"):
        validate_user_analysis(metrics)
    if manifest["stage"] == "all":
        validate_recommendations(metrics, reference)
    # 记录独立复核使用的 CSV 摘要，方便核对结果、源文件和提交代码是否对应同一批次。
    for name in ("movies.csv", "ratings.csv", "tags.csv", "movies_zh.csv"):
        with (reference / name).open("rb") as source:
            manifest.setdefault("reference_sha256", {})[name] = hashlib.file_digest(source, "sha256").hexdigest()
    (artifacts / "verified_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    imported = import_ranking(manifest, ranking, metrics, build_profiles(reference))
    print(f"{'Imported' if imported else 'Already imported'} {run_id} ({manifest['application_id']}). Verified {len(metrics)} datasets.")


if __name__ == "__main__":
    main()

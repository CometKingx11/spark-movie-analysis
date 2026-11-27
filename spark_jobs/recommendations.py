from math import log2
from time import monotonic

from pyspark.ml.recommendation import ALS
from pyspark.sql import Window, functions as F


SEED = 42
MAX_ITER = 8
PARAMETERS = [(rank, reg) for rank in (10, 20) for reg in (0.05, 0.1)]
TOP_K = 5
RELEVANT_RATING = 4.0
MIN_RATING_COUNT = 5


def split_ratings(ratings):
    by_user = Window.partitionBy("userId")
    order = by_user.orderBy(F.xxhash64("userId", "movieId", F.lit(SEED)), "movieId")
    # 在每个用户内部用固定哈希顺序切分训练、验证和测试集。
    # 每位用户至少保留一条训练记录，验证和测试仍可能包含训练未见的电影。
    return (
        ratings.select("userId", "movieId", "rating")
        .withColumn("position", F.row_number().over(order))
        .withColumn("size", F.count("*").over(by_user))
        .withColumn("train_size", F.greatest(F.lit(1), F.floor(F.col("size") * 0.70)))
        .withColumn("test_size", F.floor(F.col("size") * 0.15))
        .withColumn(
            "split",
            F.when(F.col("position") <= F.col("train_size"), "train")
            .when(F.col("position") > F.col("size") - F.col("test_size"), "test")
            .otherwise("validation"),
        )
        .select("userId", "movieId", "rating", "split")
    )


def fit_als(data, rank, reg):
    return ALS(
        userCol="userId", itemCol="movieId", ratingCol="rating",
        rank=rank, regParam=reg, maxIter=MAX_ITER, seed=SEED,
        numUserBlocks=4, numItemBlocks=4, checkpointInterval=-1,
        coldStartStrategy="drop", nonnegative=True,
    ).fit(data)


def prediction_errors(model, evaluation, training, total):
    # 均分基线只使用本轮训练数据。两套误差在 ALS 成功预测的同一组记录上计算，
    # 覆盖率单独记录，说明冷启动丢弃了多少评估样本。
    movie_average = training.groupBy("movieId").agg(F.avg("rating").alias("movie_mean"))
    global_average = training.agg(F.avg("rating")).first()[0]
    scored = model.transform(evaluation).join(movie_average, "movieId", "left")
    scored = scored.withColumn("baseline", F.coalesce("movie_mean", F.lit(global_average)))
    als_error = F.col("prediction") - F.col("rating")
    baseline_error = F.col("baseline") - F.col("rating")
    summary = scored.agg(
        F.count("*").alias("predicted"),
        F.sqrt(F.avg(als_error * als_error)).alias("rmse"),
        F.avg(F.abs(als_error)).alias("mae"),
        F.sqrt(F.avg(baseline_error * baseline_error)).alias("baseline_rmse"),
        F.avg(F.abs(baseline_error)).alias("baseline_mae"),
    ).first().asDict()
    summary.update(total=total, coverage=summary["predicted"] / total)
    return summary


def evaluate_models(ratings):
    # ALS 对每个用户与电影组合使用最新评分。时间相同时以评分值确定固定顺序。
    history = Window.partitionBy("userId", "movieId").orderBy(F.desc("timestamp"), F.desc("rating"))
    latest = ratings.withColumn("position", F.row_number().over(history)).where("position = 1")
    latest = latest.select("userId", "movieId", "rating").cache()
    splits = split_ratings(latest).cache()
    try:
        counts = {row["split"]: row["count"] for row in splits.groupBy("split").count().collect()}
        training = splits.where("split = 'train'").drop("split")
        validation = splits.where("split = 'validation'").drop("split")
        test = splits.where("split = 'test'").drop("split")
        train_validation = splits.where("split <> 'test'").drop("split")
        comparisons = []
        for rank, reg in PARAMETERS:
            started = monotonic()
            model = fit_als(training, rank, reg)
            train_seconds = monotonic() - started
            scores = prediction_errors(model, validation, training, counts["validation"])
            comparisons.append(dict(scores, rank=rank, reg_param=reg, train_seconds=train_seconds))
            print(f"ALS_VALIDATION rank={rank} reg={reg} rmse={scores['rmse']}", flush=True)

        # 验证集负责选参，测试集只评估选定配置在训练集与验证集合并后得到的模型。
        best = min(comparisons, key=lambda row: (row["rmse"], row["mae"], row["rank"], row["reg_param"]))
        model = fit_als(train_validation, best["rank"], best["reg_param"])
        final = prediction_errors(model, test, train_validation, counts["test"])
        ranking = evaluate_ranking(model, test, train_validation)
        print(f"ALS_TEST rmse={final['rmse']} coverage={final['coverage']}", flush=True)
        # 测试评价已经结束。展示模型再用全量数据训练，以便推荐利用完整历史。
        model = fit_als(latest, best["rank"], best["reg_param"])
        return latest, model, {
            "seed": SEED, "max_iter": MAX_ITER, "split_counts": counts,
            "selected_rank": best["rank"], "selected_reg_param": best["reg_param"],
            "validation": comparisons, "test": final, "ranking": ranking,
            "baseline": "training_movie_mean_or_global_mean",
            "display_min_rating_count": MIN_RATING_COUNT,
        }
    finally:
        splits.unpersist()


def als_top_movies(model, history, users, eligible_movies):
    # 排名使用原始预测分。前 100 项过滤后不足五部的用户，才补算其全部合格候选。
    seen = history.select("userId", "movieId")
    quick = (
        model.recommendForUserSubset(users, 100).select("userId", F.explode("recommendations").alias("candidate"))
        .select("userId", "candidate.movieId", F.col("candidate.rating").alias("prediction"))
        .join(eligible_movies, "movieId", "left_semi")
        .join(seen, ["userId", "movieId"], "left_anti").cache()
    )
    try:
        counts = quick.groupBy("userId").count()
        need_full_scan = users.join(counts, "userId", "left").fillna(0, ["count"])
        need_full_scan = need_full_scan.where(F.col("count") < TOP_K).select("userId")
        expanded = need_full_scan.crossJoin(eligible_movies).join(seen, ["userId", "movieId"], "left_anti")
        pool = quick.join(need_full_scan, "userId", "left_anti").unionByName(
            model.transform(expanded).select("userId", "movieId", "prediction"),
        )
        order = Window.partitionBy("userId").orderBy(F.desc("prediction"), "movieId")
        ranked = pool.withColumn("rank", F.row_number().over(order)).where(F.col("rank") <= TOP_K)
        return ranked.orderBy("userId", "rank").collect()
    finally:
        quick.unpersist()


def evaluate_ranking(model, test, training):
    # 所有方法共用至少有一部测试高分电影的用户，冷启动电影也保留在召回分母。
    targets = test.where(F.col("rating") >= RELEVANT_RATING).groupBy("userId").agg(
        F.collect_set("movieId").alias("movies"),
    ).cache()
    support = training.groupBy("movieId").count().cache()
    try:
        relevant = {row.userId: set(row.movies) for row in targets.collect()}
        users = targets.select("userId")
        movie_counts = {row.movieId: row["count"] for row in support.collect()}
        popular = sorted(movie_counts, key=lambda movie: (-movie_counts[movie], movie))
        seen = training.join(users, "userId", "left_semi").groupBy("userId").agg(
            F.collect_set("movieId").alias("movies"),
        )
        popularity_lists = {}
        for row in seen.collect():
            rated = set(row.movies)
            popularity_lists[row.userId] = [movie for movie in popular[:len(rated) + TOP_K] if movie not in rated][:TOP_K]
        variants = [("popularity", 1, popularity_lists)]
        for method, minimum in (("als", 1), ("als_min_ratings", MIN_RATING_COUNT)):
            eligible = support.where(F.col("count") >= minimum).select("movieId")
            predictions = {}
            for row in als_top_movies(model, training, users, eligible):
                predictions.setdefault(row.userId, []).append(row.movieId)
            variants.append((method, minimum, predictions))

        discounts = [1 / log2(rank + 2) for rank in range(TOP_K)]
        results = []
        for method, minimum, predictions in variants:
            recall = ndcg = small_sample = recommended = 0
            for user, movies in relevant.items():
                ranked = predictions.get(user, [])
                hits = [movie in movies for movie in ranked]
                recall += sum(hits) / len(movies)
                ndcg += sum(hit * weight for hit, weight in zip(hits, discounts)) / sum(discounts[:len(movies)])
                small_sample += sum(movie_counts[movie] < MIN_RATING_COUNT for movie in ranked)
                recommended += len(ranked)
            results.append({
                "method": method, "min_rating_count": minimum,
                "recall": recall / len(relevant), "ndcg": ndcg / len(relevant),
                "recommended": recommended, "low_support": small_sample,
                "eligible_targets": sum(movie_counts.get(movie, 0) >= minimum for movies in relevant.values() for movie in movies),
            })
        return {
            "k": TOP_K, "relevance_threshold": RELEVANT_RATING, "users": len(relevant),
            "targets": sum(map(len, relevant.values())), "low_support_threshold": MIN_RATING_COUNT,
            "methods": results,
        }
    finally:
        targets.unpersist()
        support.unpersist()


def recommend_movies(model, history, catalog):
    # 展示候选与 Top 5 对照实验的结论保持一致：只从评分次数达到 MIN_RATING_COUNT 的电影中选，
    # 否则预测分几乎不区分候选，页面会把只有一两条评分的冷门片排进前五。
    users = history.select("userId").distinct()
    eligible = catalog.where(F.col("rating_count") >= MIN_RATING_COUNT).select("movieId")
    movie_fields = ("movieId", "title", "title_zh", "genres", "rating_count")
    movies = {row.movieId: row.asDict() for row in catalog.select(*movie_fields).collect()}
    return [
        {**movies[row.movieId], **row.asDict(), "display_rating": min(5.0, max(0.5, row.prediction))}
        for row in als_top_movies(model, history, users, eligible)
    ]

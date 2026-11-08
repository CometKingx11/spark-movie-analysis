from collections import defaultdict
from math import ceil, isfinite
from statistics import mean, pstdev

from pyspark.ml.clustering import KMeans
from pyspark.ml.evaluation import ClusteringEvaluator
from pyspark.ml.feature import StandardScaler, VectorAssembler
from pyspark.ml.stat import Correlation
from pyspark.sql import functions as F


def correlation(frame, key, x, y):
    points = [row.asDict() for row in frame.select(key, x, y).orderBy(key).collect()]
    result = {"sample_size": len(points), "x": x, "y": y, "points": points}
    # Spearman 与 Pearson 共用同一对输入列，保证系数、散点和样本量对应同一批样本。
    vectors = VectorAssembler(inputCols=[x, y], outputCol="features").transform(frame).select("features").cache()
    try:
        for method in ("spearman", "pearson"):
            coefficient = float(Correlation.corr(vectors, "features", method).first()[0][0, 1])
            result[method] = coefficient if isfinite(coefficient) else None
    finally:
        vectors.unpersist()
    return result


def compute_correlations(users, catalog, tags):
    # 标签先按电影聚合，避免逐条连接标签时重复计入电影评分。没有标签的已评分电影记为 0。
    movie_tags = tags.groupBy("movieId").agg(F.count("*").alias("tag_count"))
    rated_movies = catalog.where("rating_count > 0").join(movie_tags, "movieId", "left").fillna(0, ["tag_count"]).cache()
    try:
        return {
            "user_activity": correlation(users, "userId", "rating_count", "average_rating"),
            "movie_tags_all": correlation(rated_movies, "movieId", "tag_count", "average_rating"),
            "movie_tags_at_least_20": correlation(
                rated_movies.where("rating_count >= 20"), "movieId", "tag_count", "average_rating",
            ),
        }
    finally:
        rated_movies.unpersist()


def cluster_users(users):
    # 评分次数长尾明显，先压缩计数再统一量纲，使距离同时反映活跃度、均分和方差。
    raw = VectorAssembler(
        inputCols=["log_count", "average_rating", "variance"], outputCol="unscaled",
    ).transform(users.withColumn("log_count", F.log1p("rating_count")))
    features = StandardScaler(inputCol="unscaled", outputCol="features", withMean=True).fit(raw).transform(raw)
    features = features.drop("unscaled", "log_count").cache()
    evaluator = ClusteringEvaluator(distanceMeasure="squaredEuclidean")
    experiments = []
    members = {}
    sample_size = features.count()
    # 向上取整后，最小群体的人数至少占总样本的 2%。
    min_group_size = ceil(sample_size * 0.02)
    try:
        for k in range(2, 7):
            for seed in (42, 43):
                model = KMeans(k=k, seed=seed, maxIter=20).fit(features)
                predicted = model.transform(features).cache()
                try:
                    sizes = sorted(row["count"] for row in predicted.groupBy("prediction").count().collect())
                    score = float(evaluator.evaluate(predicted))
                    experiments.append({
                        "k": k, "seed": seed, "silhouette": score,
                        "group_sizes": sizes, "min_size": min(sizes),
                    })
                    members[(k, seed)] = [row.asDict() for row in predicted.drop("features").collect()]
                finally:
                    predicted.unpersist()
    finally:
        features.unpersist()

    by_k = defaultdict(list)
    for experiment in experiments:
        by_k[experiment["k"]].append(experiment)
    comparison = [
        {
            "k": k,
            "mean_silhouette": mean(run["silhouette"] for run in runs),
            "sd_silhouette": pstdev(run["silhouette"] for run in runs),
            "size_threshold_met": all(run["min_size"] >= min_group_size for run in runs),
        }
        for k, runs in sorted(by_k.items())
    ]
    # 两个种子都达标的 K 优先参与比较。没有达标方案时，在全部 K 中按轮廓系数比较。
    # 与最佳平均分相差不超过 0.02 时选较小的 K，再选该 K 得分最高的种子。
    eligible = [row for row in comparison if row["size_threshold_met"]] or comparison
    best_mean = max(row["mean_silhouette"] for row in eligible)
    selected = min((row for row in eligible if best_mean - row["mean_silhouette"] <= 0.02), key=lambda row: row["k"])
    best_run = max(by_k[selected["k"]], key=lambda row: (row["silhouette"], -row["seed"]))
    rows = members[(selected["k"], best_run["seed"])]
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["prediction"]].append(row)
    groups = []
    assignments = []
    # K-means 的原始类别编号随训练变化。展示按组内评分次数排序，并汇总原始量纲。
    for number, (_, group) in enumerate(
        sorted(grouped.items(), key=lambda item: (mean(row["rating_count"] for row in item[1]), item[0])),
        start=1,
    ):
        groups.append({
            "group": number, "users": len(group),
            "average_count": mean(row["rating_count"] for row in group),
            "average_rating": mean(row["average_rating"] for row in group),
            "average_variance": mean(row["variance"] for row in group),
        })
        assignments.extend({"userId": row["userId"], "group": number} for row in group)
    return {
        "selected_k": selected["k"], "selected_seed": best_run["seed"],
        "silhouette": best_run["silhouette"], "sample_size": sample_size,
        "min_group_size": min_group_size, "experiments": experiments,
        "comparison": comparison, "groups": groups, "assignments": sorted(assignments, key=lambda row: row["userId"]),
    }

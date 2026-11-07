from time import monotonic

from pyspark.ml.recommendation import ALS
from pyspark.sql import Window, functions as F


SEED = 42
MAX_ITER = 8
PARAMETERS = [(rank, reg) for rank in (10, 20) for reg in (0.05, 0.1)]


def split_ratings(ratings):
    by_user = Window.partitionBy("userId")
    order = by_user.orderBy(F.xxhash64("userId", "movieId", F.lit(SEED)), "movieId")
    # Per-user hashing makes the split reproducible and preserves known users in training.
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
    # A current rating per user/movie is defined as the last event, with rating as a stable tie-break.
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

        best = min(comparisons, key=lambda row: (row["rmse"], row["mae"], row["rank"], row["reg_param"]))
        model = fit_als(train_validation, best["rank"], best["reg_param"])
        final = prediction_errors(model, test, train_validation, counts["test"])
        print(f"ALS_TEST rmse={final['rmse']} coverage={final['coverage']}", flush=True)
        model = fit_als(latest, best["rank"], best["reg_param"])
        return latest, model, {
            "seed": SEED, "max_iter": MAX_ITER, "split_counts": counts,
            "selected_rank": best["rank"], "selected_reg_param": best["reg_param"],
            "validation": comparisons, "test": final,
            "baseline": "training_movie_mean_or_global_mean",
        }
    finally:
        splits.unpersist()


def recommend_movies(model, ratings, catalog):
    seen = ratings.select("userId", "movieId")
    quick = (
        model.recommendForAllUsers(100).select("userId", F.explode("recommendations").alias("candidate"))
        .select("userId", "candidate.movieId", F.col("candidate.rating").alias("prediction"))
        .join(seen, ["userId", "movieId"], "left_anti").cache()
    )
    try:
        counts = quick.groupBy("userId").count()
        need_full_scan = seen.select("userId").distinct().join(counts, "userId", "left").fillna(0, ["count"])
        need_full_scan = need_full_scan.where("count < 5").select("userId")
        known_items = model.itemFactors.select(F.col("id").alias("movieId"))
        expanded = need_full_scan.crossJoin(known_items).join(seen, ["userId", "movieId"], "left_anti")
        pool = quick.join(need_full_scan, "userId", "left_anti").unionByName(
            model.transform(expanded).select("userId", "movieId", "prediction"),
        )
        order = Window.partitionBy("userId").orderBy(F.desc("prediction"), "movieId")
        recommendations = (
            pool.withColumn("rank", F.row_number().over(order)).where("rank <= 5")
            .join(catalog.select("movieId", "title", "title_zh"), "movieId")
            .withColumn("display_rating", F.least(F.lit(5.0), F.greatest(F.lit(0.5), F.col("prediction"))))
            .orderBy("userId", "rank")
        )
        return [row.asDict() for row in recommendations.collect()]
    finally:
        quick.unpersist()

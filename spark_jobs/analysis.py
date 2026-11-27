import json
import sys

from pyspark.sql import SparkSession, functions as F


GENRES = {
    "(no genres listed)": "未标注", "Action": "动作", "Adventure": "冒险",
    "Animation": "动画", "Children": "儿童", "Comedy": "喜剧", "Crime": "犯罪",
    "Documentary": "纪录片", "Drama": "剧情", "Fantasy": "奇幻",
    "Film-Noir": "黑色电影", "Horror": "恐怖", "IMAX": "IMAX",
    "Musical": "音乐剧", "Mystery": "悬疑", "Romance": "爱情", "Sci-Fi": "科幻",
    "Thriller": "惊悚", "War": "战争", "Western": "西部",
}


def read_csv(spark, path, schema, multiline=False):
    return (
        spark.read.options(header=True, escape='"', multiLine=multiline)
        .schema(schema).csv(path)
    )


def load_data(spark, path):
    # 先把中文映射压成每部电影一条记录，避免后续连接放大电影数和评分数。
    titles = (
        read_csv(spark, f"{path}/movies_zh.csv",
                 "movieId INT, tmdbId STRING, titleZh STRING, overviewZh STRING, posterUrl STRING, source STRING",
                 multiline=True)
        .select("movieId", F.trim("titleZh").alias("title_zh"))
        .where(F.col("title_zh") != "")
        .groupBy("movieId").agg(F.min("title_zh").alias("title_zh"))
    )
    year = F.regexp_extract("title", r"\((\d{4})\)\s*$", 1).cast("int")
    movies = (
        read_csv(spark, f"{path}/movies.csv", "movieId INT, title STRING, genres STRING", multiline=True)
        .where("movieId > 0 AND title IS NOT NULL")
        .withColumn("year", F.when(year.between(1870, 2100), year))
        .join(titles, "movieId", "left").cache()
    )
    ids = movies.select("movieId")
    raw_ratings = read_csv(spark, f"{path}/ratings.csv", "userId INT, movieId INT, rating DOUBLE, timestamp LONG")
    # 半连接仅检查电影编号是否存在。按整条事件去重，保留同一用户在不同时点的评分。
    ratings = (
        raw_ratings.where("userId > 0 AND timestamp >= 0 AND rating BETWEEN 0.5 AND 5 AND rating * 2 = FLOOR(rating * 2)")
        .join(ids, "movieId", "left_semi").dropDuplicates().cache()
    )
    tags = (
        read_csv(spark, f"{path}/tags.csv", "userId INT, movieId INT, tag STRING, timestamp LONG", multiline=True)
        .withColumn("tag", F.lower(F.trim(F.regexp_replace("tag", r"(?U)\s+", " "))))
        .where("userId > 0 AND timestamp >= 0 AND length(tag) > 0")
        .join(ids, "movieId", "left_semi").dropDuplicates().cache()
    )
    return movies, ratings, tags, raw_ratings.count()


def records(frame):
    return [row.asDict(recursive=True) for row in frame.collect()]


def compute_statistics(movies, ratings, tags, raw_rating_count):
    by_movie = ratings.groupBy("movieId").agg(
        F.count("*").alias("rating_count"), F.sum("rating").alias("rating_sum"),
        F.avg("rating").alias("average_rating"),
    )
    # 以目录为主表保留未评分电影，评分数记为 0，均分保留为空。
    catalog = movies.join(by_movie, "movieId", "left").fillna(0, ["rating_count"]).cache()
    users = ratings.groupBy("userId").agg(
        F.count("*").alias("rating_count"), F.avg("rating").alias("average_rating"),
        F.max("rating").alias("max_rating"), F.min("rating").alias("min_rating"),
        F.var_pop("rating").alias("variance"),
    ).cache()

    totals = catalog.agg(
        F.count("*").alias("movies"),
        F.count(F.when(F.col("rating_count") > 0, True)).alias("rated_movies"),
        F.count("title_zh").alias("translated_movies"),
        F.count(F.when(F.col("year").isNull(), True)).alias("unknown_year"),
        F.sum("rating_count").alias("ratings"),
    ).first().asDict()
    totals.update(users=users.count(), tags=tags.count(), raw_ratings=raw_rating_count)
    ranking_fields = ["movieId", "title", "title_zh", "rating_count", "average_rating"]
    rated = catalog.where("rating_count > 0").select(*ranking_fields)
    popular = rated.orderBy(F.desc("rating_count"), "movieId").limit(10)
    high_rated = rated.where("rating_count >= 50").orderBy(
        F.desc("average_rating"), F.desc("rating_count"), "movieId",
    ).limit(10)

    # 类型和年份均分以原始评分条数为权重，避免只有一条评分的电影与热门电影权重相同。
    def aggregate(frame, group):
        return frame.groupBy(group).agg(
            F.count("*").alias("movie_count"), F.sum("rating_count").alias("rating_count"),
            (F.sum("rating_sum") / F.sum("rating_count")).alias("average_rating"),
        )

    genre_rows = records(aggregate(
        catalog.withColumn("genre", F.explode(F.array_distinct(F.split("genres", r"\|")))),
        "genre",
    ).orderBy(F.desc("movie_count"), "genre"))
    for row in genre_rows:
        row["label"] = GENRES.get(row["genre"], row["genre"])
    year_rows = records(aggregate(catalog.where("year IS NOT NULL"), "year").orderBy("year"))
    # Spark 的星期编号从周日 1 开始，热力图将其转换成从周一 0 开始的索引。
    timed = ratings.withColumn("utc_time", F.timestamp_seconds("timestamp"))
    heatmap = records(timed.groupBy(
        F.pmod(F.dayofweek("utc_time") + 5, F.lit(7)).alias("weekday"),
        F.hour("utc_time").alias("hour"),
    ).count().orderBy("weekday", "hour"))
    monthly = records(timed.groupBy(F.date_format("utc_time", "yyyy-MM").alias("month")).count().orderBy("month"))
    metrics = {
        "overview": totals,
        "popular": records(popular),
        "high_rated": records(high_rated),
        "genres": genre_rows,
        "years": year_rows,
        "rating_time": {"heatmap": heatmap, "monthly": monthly, "timezone": "UTC"},
        "user_behavior": records(users.orderBy("userId")),
        "tags": records(tags.groupBy("tag").count().orderBy(F.desc("count"), "tag").limit(50)),
        "rating_distribution": records(ratings.groupBy("rating").count().orderBy("rating")),
    }
    return metrics, catalog, users


def main():
    input_path, output_path, run_id, code_sha256, stage = sys.argv[1:]
    spark = SparkSession.builder.config("spark.sql.session.timeZone", "UTC").getOrCreate()
    try:
        movies, ratings, tags, raw_rating_count = load_data(spark, input_path)
        metrics, catalog, users = compute_statistics(movies, ratings, tags, raw_rating_count)
        print("STATS_DONE", flush=True)
        if stage in ("users", "all"):
            from user_analysis import cluster_users, compute_correlations

            metrics["correlations"] = compute_correlations(users, catalog, tags)
            print("CORRELATIONS_DONE", flush=True)
            metrics["clustering"] = cluster_users(users)
            print("CLUSTERING_DONE", flush=True)
        if stage == "all":
            from recommendations import evaluate_models, recommend_movies

            users.unpersist()
            tags.unpersist()
            history, model, metrics["als"] = evaluate_models(ratings)
            metrics["recommendations"] = {}
            for row in recommend_movies(model, history, catalog, metrics["als"]["global_mean"]):
                metrics["recommendations"].setdefault(str(row.pop("userId")), []).append(row)
            history.unpersist()
            metrics["catalog"] = records(catalog.select(
                "movieId", "title", "title_zh", "year", "genres", "rating_count", "average_rating",
            ).orderBy("movieId"))
            print("RECOMMENDATIONS_DONE", flush=True)

        # 单独导出热门榜供本机 CSV 复算校验，再保存页面所需的分项 JSON 和批次清单。
        spark.createDataFrame(
            [(row["movieId"], row["title"], row["title_zh"], row["rating_count"], row["average_rating"])
             for row in metrics["popular"]],
            "movieId INT, title STRING, title_zh STRING, rating_count LONG, average_rating DOUBLE",
        ).orderBy(F.desc("rating_count"), "movieId").coalesce(1).write.json(f"{output_path}/popular_movies")
        spark.createDataFrame(
            [(key, json.dumps(value, ensure_ascii=False, allow_nan=False)) for key, value in metrics.items()],
            "metric STRING, payload STRING",
        ).coalesce(1).write.json(f"{output_path}/metrics")
        spark.createDataFrame(
            [(run_id, spark.sparkContext.applicationId, input_path, code_sha256, spark.version, 3, stage)],
            ["run_id", "application_id", "input_path", "code_sha256", "spark_version", "format_version", "stage"],
        ).coalesce(1).write.json(f"{output_path}/manifest")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()

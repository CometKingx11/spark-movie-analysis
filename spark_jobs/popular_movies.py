import sys

from pyspark.sql import SparkSession, functions as F


def main():
    # 单榜作业用于验证 HDFS、YARN、回传和入库链路，也支持只准备了榜单数据的环境。
    input_path, output_path, run_id, code_sha256 = sys.argv[1:]
    spark = SparkSession.builder.getOrCreate()
    try:
        movies = (
            spark.read.option("header", True).option("escape", '"').option("multiLine", True)
            .schema("movieId INT, title STRING, genres STRING")
            .csv(f"{input_path}/movies.csv")
        )
        ratings = (
            spark.read.option("header", True)
            .schema("userId INT, movieId INT, rating DOUBLE, timestamp LONG")
            .csv(f"{input_path}/ratings.csv")
        )
        titles = (
            spark.read.option("header", True).option("escape", '"').option("multiLine", True)
            .schema("movieId INT, tmdbId STRING, titleZh STRING, overviewZh STRING, posterUrl STRING, source STRING")
            .csv(f"{input_path}/movies_zh.csv")
            .select("movieId", F.trim("titleZh").alias("title_zh"))
            .filter(F.col("title_zh") != "")
            .groupBy("movieId").agg(F.min("title_zh").alias("title_zh"))
        )
        # 评分数相同按电影编号排序。左连接中文映射使未匹配中文片名的电影仍能上榜。
        ranking = (
            ratings.groupBy("movieId")
            .agg(F.count("rating").alias("rating_count"), F.avg("rating").alias("average_rating"))
            .join(movies.select("movieId", "title"), "movieId")
            .orderBy(F.desc("rating_count"), F.asc("movieId"))
            .limit(10)
            .join(titles, "movieId", "left")
            .orderBy(F.desc("rating_count"), F.asc("movieId"))
        )
        ranking.coalesce(1).write.json(f"{output_path}/popular_movies")
        metadata = spark.createDataFrame(
            [(run_id, spark.sparkContext.applicationId, input_path, code_sha256, spark.version, 2)],
            ["run_id", "application_id", "input_path", "code_sha256", "spark_version", "format_version"],
        )
        metadata.coalesce(1).write.json(f"{output_path}/manifest")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()

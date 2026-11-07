import sys

from pyspark.sql import SparkSession, functions as F


def main():
    input_path, output_path, run_id, code_sha256 = sys.argv[1:]
    spark = SparkSession.builder.getOrCreate()
    try:
        movies = (
            spark.read.option("header", True)
            .schema("movieId INT, title STRING, genres STRING")
            .csv(f"{input_path}/movies.csv")
        )
        ratings = (
            spark.read.option("header", True)
            .schema("userId INT, movieId INT, rating DOUBLE, timestamp LONG")
            .csv(f"{input_path}/ratings.csv")
        )
        ranking = (
            ratings.groupBy("movieId")
            .agg(F.count("rating").alias("rating_count"), F.avg("rating").alias("average_rating"))
            .join(movies.select("movieId", "title"), "movieId")
            .orderBy(F.desc("rating_count"), F.asc("movieId"))
            .limit(10)
        )
        ranking.coalesce(1).write.json(f"{output_path}/popular_movies")
        metadata = spark.createDataFrame(
            [(run_id, spark.sparkContext.applicationId, input_path, code_sha256, spark.version)],
            ["run_id", "application_id", "input_path", "code_sha256", "spark_version"],
        )
        metadata.coalesce(1).write.json(f"{output_path}/manifest")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()

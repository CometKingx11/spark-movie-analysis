import argparse
import csv
import hashlib
import json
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
    for row in ratings:
        rating_sum[int(row["movieId"])] += float(row["rating"])
        time = datetime.fromtimestamp(int(row["timestamp"]), tz=timezone.utc)
        heatmap[(time.weekday(), time.hour)] += 1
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
        or sum(row["count"] for row in metrics["rating_time"]["monthly"]) != len(ratings)
        or sum(row["movie_count"] for row in metrics["years"]) + metrics["overview"]["unknown_year"] != len(movies)
        or {row["genre"]: row["movie_count"] for row in metrics["genres"]} != genres
        or [row["movieId"] for row in metrics["high_rated"]] != high_rated
        or [(row["tag"], row["count"]) for row in metrics["tags"]] != top_tags
        or metrics["overview"]["movies"] != len(movies)
        or metrics["overview"]["ratings"] != len(ratings)
        or metrics["overview"]["users"] != len(users)
    ):
        raise ValueError("Statistics do not reconcile with the Windows reference CSV files.")


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="Submit and import the MovieLens analysis batch.")
    parser.add_argument("--import-run", help="Validate and import an existing batch from artifacts.")
    parser.add_argument("--stage", default="stats", choices=["stats"])
    args = parser.parse_args()
    reference = Path(os.environ["MOVIELENS_REFERENCE_DIR"])
    run_id = args.import_run or new_run_id("analysis")
    if not re.fullmatch(r"analysis-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}", run_id):
        parser.error("Invalid analysis batch ID.")
    artifacts = ROOT / "artifacts" / run_id
    if args.import_run is None:
        artifacts.mkdir(parents=True)
        run_spark(run_id, artifacts, job=JOB, job_args=[args.stage])
    manifest, ranking = verify_ranking(run_id, artifacts, reference, job=JOB)
    result_rows = read_result(artifacts / "batch" / "metrics")
    metrics = {row["metric"]: json.loads(row["payload"]) for row in result_rows}
    if len(metrics) != len(result_rows) or metrics.get("popular") != ranking:
        # Spark may omit null fields in the standalone ranking JSON.
        normalized = [{**row, "title_zh": row.get("title_zh")} for row in ranking]
        if len(metrics) != len(result_rows) or metrics.get("popular") != normalized:
            raise ValueError("Analysis results do not match the published ranking.")
    validate_metrics(metrics, reference)
    for name in ("movies.csv", "ratings.csv", "tags.csv", "movies_zh.csv"):
        with (reference / name).open("rb") as source:
            manifest.setdefault("reference_sha256", {})[name] = hashlib.file_digest(source, "sha256").hexdigest()
    (artifacts / "verified_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    imported = import_ranking(manifest, ranking, metrics)
    print(f"{'Imported' if imported else 'Already imported'} {run_id} ({manifest['application_id']}). Verified {len(metrics)} datasets.")


if __name__ == "__main__":
    main()

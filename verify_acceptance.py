import argparse
import os
import subprocess
import sys
from uuid import uuid4

import mysql.connector

from app import app
from db import connect, connection_options
from run_popular_movies import ROOT


def check(condition, description):
    if not condition:
        raise AssertionError(description)
    print(f"PASS {description}", flush=True)


def table_counts():
    with connect() as db, db.cursor() as cursor:
        counts = {}
        for table in ("job_runs", "popular_movies", "movie_titles", "analysis_results", "movie_catalog"):
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            counts[table] = cursor.fetchone()[0]
    return counts


def verify_routes(run_id):
    client = app.test_client()
    response = client.get("/")
    check(response.status_code == 200 and run_id.encode() in response.data, "Homepage uses the restored batch")

    analysis = client.get("/api/analysis").get_json()
    metrics = analysis["metrics"]
    check(analysis["run_id"] == run_id and len(metrics["clustering"]["assignments"]) == metrics["overview"]["users"],
          "Analysis and cluster assignments use the restored batch")
    popular = client.get("/api/popular-movies").get_json()
    check(popular["run_id"] == run_id and popular["movies"][0]["movie_id"] == 356,
          "Popular ranking contains the expected first movie")

    for user_id in (1, 89, 610):
        response = client.get(f"/api/recommendations/{user_id}", query_string={"run": run_id})
        data = response.get_json()
        check(response.status_code == 200 and data["run_id"] == run_id and data["user_id"] == user_id
              and [row["rank"] for row in data["movies"]] == list(range(1, 6))
              and all(row["genres"] and row["rating_count"] > 0 for row in data["movies"]),
              f"User {user_id} has five ranked movies with genres and rating counts")
    for user_id in ("0", "-1", "1.2", "1e2", "abc", "99999999999"):
        response = client.get(f"/api/recommendations/{user_id}")
        check(response.status_code == 400 and "正整数" in response.get_json()["error"],
              f"Invalid user ID {user_id} returns a Chinese JSON error")
    response = client.get("/api/recommendations/611")
    check(response.status_code == 404 and "用户" in response.get_json()["error"], "Unknown user returns a JSON 404")

    def catalog(**query):
        response = client.get("/api/catalog", query_string=query)
        if response.status_code != 200:
            raise AssertionError(f"Catalog request failed for {query}: {response.status_code}")
        return response.get_json()

    for name in ("阿甘正传", "Forrest Gump"):
        result = catalog(q=name)
        check(result["total"] == 1 and result["movies"][0]["movieId"] == 356, f"Catalog search for {name}")
    empty = catalog(q="acceptance-no-such-movie-874930")
    check(empty["total"] == 0 and empty["movies"] == [], "Catalog search with no matches")
    low = catalog(page=-50, page_size=10)
    high = catalog(page=999999, page_size=10)
    check(low["page"] == 1 and high["page"] == high["pages"] and 0 < len(high["movies"]) <= 10,
          "Catalog clamps page bounds")
    # 目录表存在时，检索必须走 SQL 分页：总数与目录规模一致，分页数按每页条数计算。
    counts = table_counts()
    check(counts["movie_catalog"] == metrics["overview"]["movies"],
          "Catalog table holds the full movie directory")
    check(catalog(page=1, page_size=100)["pages"] == (metrics["overview"]["movies"] + 99) // 100,
          "Catalog paginates through SQL with the requested page size")
    for route in ("/api/analysis", "/api/catalog", "/api/recommendations/89"):
        response = client.get(route, query_string={"run": "acceptance-missing-run"})
        check(response.status_code == 404 and "批次" in response.get_json()["error"],
              f"{route} returns a JSON 404 for an unknown batch")


def verify_legacy_page():
    """只导入单榜批次时，首页应退回旧的热门榜页面，接口不应返回分析快照。"""
    candidates = sorted((ROOT / "artifacts").glob("popular-*"))
    if not candidates:
        print("SKIP 没有 popular-* 批次，跳过单榜页面验收", flush=True)
        return
    run_id = candidates[-1].name
    database = f"spark_movie_legacy_{uuid4().hex[:12]}"
    options = connection_options()
    previous = os.environ.get("MYSQL_DATABASE")
    os.environ["MYSQL_DATABASE"] = database
    with mysql.connector.connect(**options) as admin, admin.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4")
        try:
            command = [sys.executable, str(ROOT / "run_popular_movies.py"), "--import-run", run_id]
            subprocess.run(command, check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
            client = app.test_client()
            home = client.get("/")
            check(home.status_code == 200 and "热门电影榜" in home.get_data(as_text=True),
                  "Single-ranking batch falls back to the legacy homepage")
            check(client.get("/api/analysis").status_code == 404, "Legacy batch has no analysis snapshot")
            movies = client.get("/api/popular-movies").get_json()["movies"]
            check(len(movies) == 10 and movies[0]["movie_id"] == 356,
                  "Legacy batch still serves the popular ranking")
        finally:
            cursor.execute(f"DROP DATABASE `{database}`")
    if previous is None:
        os.environ.pop("MYSQL_DATABASE", None)
    else:
        os.environ["MYSQL_DATABASE"] = previous
    print("PASS legacy homepage database removed", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Restore and verify a complete batch in an isolated MySQL database.")
    parser.add_argument("run_id", help="Complete batch already present in artifacts/")
    args = parser.parse_args()
    database = f"spark_movie_restore_{uuid4().hex[:12]}"
    options = connection_options()
    os.environ["MYSQL_DATABASE"] = database
    sys.stdout.reconfigure(encoding="utf-8")
    with mysql.connector.connect(**options) as admin, admin.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4")
        try:
            command = [sys.executable, str(ROOT / "run_analysis.py"), "--import-run", args.run_id]
            subprocess.run(command, check=True, cwd=ROOT)
            counts = table_counts()
            check(counts["job_runs"] == 1 and counts["popular_movies"] == 10, "Empty database restored from artifacts")
            subprocess.run(command, check=True, cwd=ROOT)
            check(table_counts() == counts, "Repeated import leaves all table counts unchanged")
            verify_routes(args.run_id)
        finally:
            cursor.execute(f"DROP DATABASE `{database}`")
    print("PASS isolated restore database removed", flush=True)
    verify_legacy_page()


if __name__ == "__main__":
    main()

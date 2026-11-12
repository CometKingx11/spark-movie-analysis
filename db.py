import json
import os

import mysql.connector
from dotenv import load_dotenv


def connect():
    options = connection_options()
    return mysql.connector.connect(database=os.getenv("MYSQL_DATABASE") or "spark_movie_cxy", **options)


def connection_options():
    load_dotenv()
    return dict(
        host=os.getenv("MYSQL_HOST", "127.0.0.1"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        connection_timeout=5,
    )


def import_ranking(manifest, rows, metrics=None):
    with connect() as db, db.cursor() as cursor:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS job_runs (
                run_id VARCHAR(64) PRIMARY KEY,
                application_id VARCHAR(64) NOT NULL UNIQUE,
                input_path VARCHAR(255) NOT NULL,
                code_sha256 CHAR(64) NOT NULL,
                spark_version VARCHAR(24) NOT NULL,
                imported_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS popular_movies (
                run_id VARCHAR(64) NOT NULL,
                rank_number TINYINT UNSIGNED NOT NULL,
                movie_id INT NOT NULL,
                title VARCHAR(512) NOT NULL,
                rating_count INT UNSIGNED NOT NULL,
                average_rating DOUBLE NOT NULL,
                PRIMARY KEY (run_id, rank_number),
                UNIQUE (run_id, movie_id),
                FOREIGN KEY (run_id) REFERENCES job_runs(run_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS movie_titles (
                run_id VARCHAR(64) NOT NULL,
                movie_id INT NOT NULL,
                title_zh VARCHAR(512) NOT NULL,
                PRIMARY KEY (run_id, movie_id),
                FOREIGN KEY (run_id) REFERENCES job_runs(run_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS analysis_results (
                run_id VARCHAR(64) NOT NULL,
                metric VARCHAR(40) NOT NULL,
                payload JSON NOT NULL,
                PRIMARY KEY (run_id, metric),
                FOREIGN KEY (run_id) REFERENCES job_runs(run_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        # 表结构先准备好，再在一次事务中写入批次、榜单、片名和指标。
        try:
            cursor.execute(
                """
                INSERT INTO job_runs (run_id, application_id, input_path, code_sha256, spark_version)
                VALUES (%s, %s, %s, %s, %s)
                """,
                tuple(manifest[key] for key in ("run_id", "application_id", "input_path", "code_sha256", "spark_version")),
            )
        except mysql.connector.IntegrityError as error:
            db.rollback()
            if error.errno != 1062:
                raise
            cursor.execute("SELECT application_id, code_sha256 FROM job_runs WHERE run_id = %s", (manifest["run_id"],))
            # 批次号、YARN 应用和代码摘要一致才视为重复导入，其他唯一键冲突继续报错。
            if cursor.fetchone() != (manifest["application_id"], manifest["code_sha256"]):
                raise
            return False

        cursor.executemany(
            """
            INSERT INTO popular_movies (run_id, rank_number, movie_id, title, rating_count, average_rating)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            [
                (manifest["run_id"], rank, row["movieId"], row["title"], row["rating_count"], row["average_rating"])
                for rank, row in enumerate(rows, start=1)
            ],
        )
        translated = [(manifest["run_id"], row["movieId"], row["title_zh"]) for row in rows if row.get("title_zh")]
        if translated:
            cursor.executemany("INSERT INTO movie_titles VALUES (%s, %s, %s)", translated)
        if metrics:
            cursor.executemany(
                "INSERT INTO analysis_results (run_id, metric, payload) VALUES (%s, %s, %s)",
                [(manifest["run_id"], key, json.dumps(value, ensure_ascii=False, allow_nan=False))
                 for key, value in metrics.items()],
            )
        db.commit()
        return True


def latest_ranking():
    with connect() as db, db.cursor(dictionary=True) as cursor:
        cursor.execute("""
            SELECT r.run_id, r.application_id, p.rank_number, p.movie_id,
                   p.title, t.title_zh, p.rating_count, p.average_rating
            FROM (
                SELECT run_id, application_id FROM job_runs
                ORDER BY imported_at DESC, run_id DESC LIMIT 1
            ) AS r
            JOIN popular_movies p ON p.run_id = r.run_id
            LEFT JOIN movie_titles t ON t.run_id = p.run_id AND t.movie_id = p.movie_id
            ORDER BY p.rank_number
        """)
        rows = cursor.fetchall()
    if not rows:
        return {"run_id": None, "application_id": None, "movies": []}
    return {
        "run_id": rows[0]["run_id"],
        "application_id": rows[0]["application_id"],
        "movies": [
            {key: value for key, value in row.items() if key not in ("run_id", "application_id")}
            for row in rows
        ],
    }


def latest_analysis(run_id=None, metrics=None):
    # 先选批次再取指标。未指定批次时优先显示含推荐和聚类的完整结果，
    # 避免排查时新导入的统计批次覆盖已有的答辩页面。
    metric_filter = ""
    params = [run_id, run_id]
    if metrics:
        metric_filter = "WHERE a.metric IN (" + ", ".join(["%s"] * len(metrics)) + ")"
        params.extend(metrics)
    with connect() as db, db.cursor(dictionary=True) as cursor:
        cursor.execute(f"""
            SELECT r.run_id, r.application_id, a.metric, a.payload
            FROM (
                SELECT j.run_id, j.application_id FROM job_runs j
                JOIN analysis_results o ON o.run_id = j.run_id AND o.metric = 'overview'
                LEFT JOIN analysis_results f ON f.run_id = j.run_id AND f.metric = 'recommendations'
                LEFT JOIN analysis_results c ON c.run_id = j.run_id AND c.metric = 'clustering'
                WHERE (%s IS NULL OR j.run_id = %s)
                ORDER BY (f.run_id IS NOT NULL) DESC, (c.run_id IS NOT NULL) DESC,
                         j.imported_at DESC, j.run_id DESC LIMIT 1
            ) AS r
            JOIN analysis_results a ON a.run_id = r.run_id
            {metric_filter}
        """, params)
        rows = cursor.fetchall()
    if not rows:
        return {"run_id": None, "application_id": None, "metrics": {}}
    return {
        "run_id": rows[0]["run_id"],
        "application_id": rows[0]["application_id"],
        "metrics": {row["metric"]: json.loads(row["payload"]) for row in rows},
    }

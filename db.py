import os

import mysql.connector
from dotenv import load_dotenv


def connect():
    load_dotenv()
    return mysql.connector.connect(
        host=os.getenv("MYSQL_HOST", "127.0.0.1"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        database="spark_movie_cxy",
        connection_timeout=5,
    )


def import_ranking(manifest, rows):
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

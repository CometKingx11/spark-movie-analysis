import json
import os

import mysql.connector
from dotenv import load_dotenv
from mysql.connector import pooling


# 建立一次连接的握手约 90 ms，远大于查询本身的开销，因此按库名缓存连接池。
# 临时库（验收脚本）会得到各自的池；池被占满时退回直连，不因缺连接直接报错。
_POOLS = {}
DEFAULT_DATABASE = "spark_movie_cxy"


def database_name():
    return os.getenv("MYSQL_DATABASE") or DEFAULT_DATABASE


def connect(database=None):
    name = database or database_name()
    options = connection_options()
    try:
        pool = _POOLS.get(name)
        if pool is None:
            pool = pooling.MySQLConnectionPool(
                pool_name=f"movie_{name}"[:64],
                pool_size=int(os.getenv("MYSQL_POOL_SIZE", "8")),
                database=name,
                **options,
            )
            _POOLS[name] = pool
        return pool.get_connection()
    except mysql.connector.Error:
        # 池耗尽或初始化失败时退回单次连接，保证请求仍然可用。
        return mysql.connector.connect(database=name, **options)


def connection_options():
    load_dotenv()
    return dict(
        host=os.getenv("MYSQL_HOST", "127.0.0.1"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        connection_timeout=5,
    )


def _import_catalog(cursor, run_id, rows):
    # 目录按批次整体替换，重跑同一批次不会留下上一版的行。
    cursor.execute("DELETE FROM movie_catalog WHERE run_id = %s", (run_id,))
    cursor.executemany(
        """
        INSERT INTO movie_catalog
            (run_id, movie_id, title, title_zh, release_year, genres, rating_count, average_rating)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        [
            (run_id, row["movieId"], row["title"], row.get("title_zh"), row.get("year"),
             row["genres"], row["rating_count"], row.get("average_rating"))
            for row in rows
        ],
    )


def _ensure_column(cursor, table, column, definition):
    """按需补列。CREATE TABLE IF NOT EXISTS 不会改动已存在的表，旧库需要这一步。"""
    cursor.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = %s AND column_name = %s
    """, (table, column))
    if cursor.fetchone() is None:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _import_profiles(cursor, run_id, profiles):
    """写入电影画像与用户偏好。两类数据都由参考 CSV 汇总而来，按批次整体替换。"""
    movies = profiles.get("movies") or []
    users = profiles.get("users") or []
    cursor.execute("DELETE FROM movie_profiles WHERE run_id = %s", (run_id,))
    cursor.execute("DELETE FROM user_profiles WHERE run_id = %s", (run_id,))
    if movies:
        cursor.executemany(
            "INSERT INTO movie_profiles (run_id, movie_id, distribution, tags) VALUES (%s, %s, %s, %s)",
            [(run_id, row["movieId"], json.dumps(row["distribution"]), json.dumps(row["tags"], ensure_ascii=False))
             for row in movies],
        )
    if users:
        cursor.executemany(
            """
            INSERT INTO user_profiles
                (run_id, user_id, rating_count, average_rating, top_genres, top_movies, genre_stats)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [(run_id, row["userId"], row["rating_count"], row["average_rating"],
              json.dumps(row["genres"], ensure_ascii=False), json.dumps(row["movies"], ensure_ascii=False),
              json.dumps(row.get("genre_stats") or {}, ensure_ascii=False))
             for row in users],
        )


def import_ranking(manifest, rows, metrics=None, profiles=None):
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
        # 电影目录单独建表，让检索和分页由 MySQL 完成，避免每次请求反序列化整份 JSON。
        # 早期批次没有这张表的数据，查询端会自动退回 analysis_results 里的 catalog 指标。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS movie_catalog (
                run_id VARCHAR(64) NOT NULL,
                movie_id INT NOT NULL,
                title VARCHAR(512) NOT NULL,
                title_zh VARCHAR(512) NULL,
                release_year SMALLINT NULL,
                genres VARCHAR(255) NOT NULL,
                rating_count INT UNSIGNED NOT NULL,
                average_rating DOUBLE NULL,
                PRIMARY KEY (run_id, movie_id),
                KEY idx_catalog_title (run_id, title(191)),
                KEY idx_catalog_title_zh (run_id, title_zh(191)),
                FOREIGN KEY (run_id) REFERENCES job_runs(run_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        # 单片评分分布与常见标签：详情抽屉按 movie_id 取一行，避免每次请求都去扫原始 CSV。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS movie_profiles (
                run_id VARCHAR(64) NOT NULL,
                movie_id INT NOT NULL,
                distribution JSON NOT NULL,
                tags JSON NOT NULL,
                PRIMARY KEY (run_id, movie_id),
                FOREIGN KEY (run_id) REFERENCES job_runs(run_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        # 用户偏好：最常看的类型与历史高分电影，推荐页用它与 Top 5 对照。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_profiles (
                run_id VARCHAR(64) NOT NULL,
                user_id INT NOT NULL,
                rating_count INT UNSIGNED NOT NULL,
                average_rating DOUBLE NOT NULL,
                top_genres JSON NOT NULL,
                top_movies JSON NOT NULL,
                genre_stats JSON NULL,
                PRIMARY KEY (run_id, user_id),
                FOREIGN KEY (run_id) REFERENCES job_runs(run_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        # genre_stats 是后加的列：老库建表时没有，这里补一次再写数据。
        _ensure_column(cursor, "user_profiles", "genre_stats", "JSON NULL")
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
            # 目录表是后加的：已导入的历史批次在目录为空时补一次，避免旧页面查不到数据。
            if metrics and metrics.get("catalog"):
                cursor.execute("SELECT 1 FROM movie_catalog WHERE run_id = %s LIMIT 1", (manifest["run_id"],))
                if cursor.fetchone() is None:
                    _import_catalog(cursor, manifest["run_id"], metrics["catalog"])
                    db.commit()
            # 画像表同样是后加的：重复导入时若为空、或旧行缺 genre_stats，就补写一次，
            # 历史批次不用重跑 Spark。
            if profiles and profiles.get("movies"):
                cursor.execute("SELECT 1 FROM movie_profiles WHERE run_id = %s LIMIT 1", (manifest["run_id"],))
                incomplete = cursor.fetchone() is None
                if not incomplete:
                    cursor.execute(
                        "SELECT 1 FROM user_profiles WHERE run_id = %s AND genre_stats IS NULL LIMIT 1",
                        (manifest["run_id"],),
                    )
                    incomplete = cursor.fetchone() is not None
                if incomplete:
                    _import_profiles(cursor, manifest["run_id"], profiles)
                    db.commit()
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
            if metrics.get("catalog"):
                _import_catalog(cursor, manifest["run_id"], metrics["catalog"])
        if profiles:
            _import_profiles(cursor, manifest["run_id"], profiles)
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


def has_catalog(run_id):
    try:
        with connect() as db, db.cursor() as cursor:
            cursor.execute("SELECT 1 FROM movie_catalog WHERE run_id = %s LIMIT 1", (run_id,))
            return cursor.fetchone() is not None
    except mysql.connector.ProgrammingError as error:
        # 目录表是后加的：还没执行过导入的库没有这张表，交给调用方退回 JSON 指标。
        if error.errno != 1146:
            raise
        return False


def catalog_page(run_id, query="", page=1, page_size=20, genre=""):
    """按批次检索电影目录。该批次没有目录表数据时返回 None，由调用方退回 JSON 指标。"""
    if not has_catalog(run_id):
        return None
    where = "WHERE run_id = %s"
    params = [run_id]
    if query:
        # LOCATE 避免 LIKE 通配符转义问题；9,742 行的全表扫描远快于反序列化整份 JSON。
        where += " AND (LOCATE(%s, LOWER(title)) > 0 OR LOCATE(%s, LOWER(COALESCE(title_zh, ''))) > 0)"
        params.extend([query, query])
    if genre:
        # genres 以竖线分隔，换成逗号后用 FIND_IN_SET 精确匹配，不受通配符影响。
        where += " AND FIND_IN_SET(%s, REPLACE(genres, '|', ',')) > 0"
        params.append(genre)
    with connect() as db, db.cursor(dictionary=True) as cursor:
        cursor.execute(f"SELECT COUNT(*) AS total FROM movie_catalog {where}", params)
        total = cursor.fetchone()["total"]
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(pages, max(1, page))
        cursor.execute(f"""
            SELECT movie_id, title, title_zh, release_year, genres, rating_count, average_rating
            FROM movie_catalog {where}
            ORDER BY movie_id
            LIMIT %s OFFSET %s
        """, params + [page_size, (page - 1) * page_size])
        rows = cursor.fetchall()
    return {
        "run_id": run_id, "total": total, "page": page, "pages": pages, "genre": genre,
        "movies": [
            {"movieId": row["movie_id"], "title": row["title"], "title_zh": row["title_zh"],
             "year": row["release_year"], "genres": row["genres"],
             "rating_count": row["rating_count"], "average_rating": row["average_rating"]}
            for row in rows
        ],
    }


def movie_detail(run_id, movie_id):
    """单片详情：目录表提供基础信息，画像表提供评分分布与常见标签。

    两张表都是后加的，旧库可能还没建；缺表时返回基础信息并把分布与标签留空，
    页面照常打开，只是少了这两个区块。
    """
    with connect() as db, db.cursor(dictionary=True) as cursor:
        try:
            cursor.execute("""
                SELECT movie_id, title, title_zh, release_year, genres, rating_count, average_rating
                FROM movie_catalog WHERE run_id = %s AND movie_id = %s
            """, (run_id, movie_id))
        except mysql.connector.ProgrammingError as error:
            if error.errno != 1146:
                raise
            return None
        row = cursor.fetchone()
        if row is None:
            return None
        profile = None
        try:
            cursor.execute(
                "SELECT distribution, tags FROM movie_profiles WHERE run_id = %s AND movie_id = %s",
                (run_id, movie_id),
            )
            profile = cursor.fetchone()
        except mysql.connector.ProgrammingError as error:
            if error.errno != 1146:
                raise
    return {
        "movie": {
            "movieId": row["movie_id"], "title": row["title"], "title_zh": row["title_zh"],
            "year": row["release_year"], "genres": row["genres"],
            "rating_count": row["rating_count"], "average_rating": row["average_rating"],
        },
        "distribution": json.loads(profile["distribution"]) if profile else [],
        "tags": json.loads(profile["tags"]) if profile else [],
    }


def user_preference(run_id, user_id):
    """用户历史偏好：最常看的类型与历史高分电影。没有该用户时返回 None。"""
    with connect() as db, db.cursor(dictionary=True) as cursor:
        try:
            cursor.execute("""
                SELECT rating_count, average_rating, top_genres, top_movies, genre_stats
                FROM user_profiles WHERE run_id = %s AND user_id = %s
            """, (run_id, user_id))
            row = cursor.fetchone()
        except mysql.connector.ProgrammingError as error:
            if error.errno == 1146:
                return None
            if error.errno != 1054:
                raise
            # 补列之前建立的库没有 genre_stats，先按旧结构取，重新导入时会补上。
            cursor.execute("""
                SELECT rating_count, average_rating, top_genres, top_movies
                FROM user_profiles WHERE run_id = %s AND user_id = %s
            """, (run_id, user_id))
            row = cursor.fetchone()
    if row is None:
        return None
    return {
        "rating_count": row["rating_count"],
        "average_rating": row["average_rating"],
        "genres": json.loads(row["top_genres"]),
        "movies": json.loads(row["top_movies"]),
        # 按类型统计的完整分布，前端据此判断某条推荐与该用户历史的重合度。
        "genre_stats": json.loads(row["genre_stats"]) if row.get("genre_stats") else {},
    }

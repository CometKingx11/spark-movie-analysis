"""生成或校验 MovieLens 中文片名映射 movies_zh.csv。

该文件是 Spark 作业的输入之一：`spark_jobs/analysis.py` 用 movieId 关联 titleZh，
在页面上显示中文片名，缺失时回退英文原名。它不在 Spark 作业内生成，因为查询外部
电影库属于一次性的数据准备工作，与每次运行的分布式计算无关。

两种用法：

    # 1) 校验现有文件的完整性，不联网、不写文件（默认方式）
    python scripts/build_movies_zh.py --verify "D:/桌面/文档/毕设/数据集/ml-latest-small"

    # 2) 用本地缓存的 TMDB 记录重建文件
    python scripts/build_movies_zh.py --rebuild <数据目录> --cache tmdb_cache.json

缓存格式为 JSON 对象，键是 TMDB 编号（字符串），值包含 title / overview / poster：

    {"862": {"title": "玩具总动员", "overview": "在胡迪的带领下…", "poster": "/tXAhMF48GYc.jpg"}}

缓存需要自行获得并保存在本地。脚本只做确定性的拼接：按 links.csv 的 tmdbId 匹配，
同一 movieId 保留字典序最小的中文名，与 Spark 侧 `min(title_zh)` 的口径一致，
保证重建结果可复算。
"""

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

COLUMNS = ("movieId", "tmdbId", "titleZh", "overviewZh", "posterUrl", "source")
POSTER_PREFIX = "https://media.themoviedb.org/t/p/w500"
SOURCE = "tmdb-public-page"


def read_rows(directory):
    with (directory / "movies_zh.csv").open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def read_movie_ids(directory):
    with (directory / "movies.csv").open(encoding="utf-8-sig", newline="") as source:
        return {int(row["movieId"]) for row in csv.DictReader(source)}


def verify(directory):
    if not (directory / "movies_zh.csv").is_file():
        raise SystemExit(f"找不到 {directory / 'movies_zh.csv'}")
    rows = read_rows(directory)
    catalogue = read_movie_ids(directory)
    titles = [row for row in rows if (row.get("titleZh") or "").strip()]
    ids = [int(row["movieId"]) for row in rows]
    duplicates = len(ids) - len(set(ids))
    unknown = sorted({int(row["movieId"]) for row in rows} - catalogue)
    digest = hashlib.sha256((directory / "movies_zh.csv").read_bytes()).hexdigest()
    print(f"文件          {directory / 'movies_zh.csv'}")
    print(f"数据行数      {len(rows)}（去重后 {len(set(ids))} 个 movieId，重复行 {duplicates}）")
    print(f"有中文片名    {len(titles)} 条，占目录 {len(titles) / len(catalogue):.2%}")
    print(f"不在 movies.csv 的 movieId  {len(unknown)}{'（' + str(unknown[:5]) + '…）' if unknown else ''}")
    print(f"SHA-256       {digest}")
    print(f"覆盖率与 verified_manifest.json 中的 reference_sha256 一致即可确认批次用的是这份文件。")


def rebuild(directory, cache_path):
    with Path(cache_path).open(encoding="utf-8") as source:
        cache = json.load(source)
    best = {}
    with (directory / "links.csv").open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            record = cache.get(str(row.get("tmdbId") or "").strip())
            if not record or not (record.get("title") or "").strip():
                continue
            movie_id = int(row["movieId"])
            title = record["title"].strip()
            # 同一部电影可能有多条记录，按字典序取最小，与 Spark 侧 min(title_zh) 一致。
            if movie_id not in best or title < best[movie_id]["titleZh"]:
                best[movie_id] = {
                    "movieId": movie_id,
                    "tmdbId": row["tmdbId"],
                    "titleZh": title,
                    "overviewZh": (record.get("overview") or "").strip(),
                    "posterUrl": POSTER_PREFIX + record["poster"] if record.get("poster") else "",
                    "source": SOURCE,
                }
    target = directory / "movies_zh.csv"
    with target.open("w", encoding="utf-8-sig", newline="") as destination:
        writer = csv.DictWriter(destination, fieldnames=COLUMNS)
        writer.writeheader()
        for movie_id in sorted(best):
            writer.writerow(best[movie_id])
    print(f"已写入 {target}，共 {len(best)} 条中文片名。建议随后执行 --verify 复核覆盖率。")


def main():
    parser = argparse.ArgumentParser(description="校验或重建 MovieLens 中文片名映射。")
    parser.add_argument("directory", help="包含 movies.csv / links.csv / movies_zh.csv 的数据目录")
    parser.add_argument("--verify", action="store_true", help="只校验现有文件（不指定参数时的默认行为）")
    parser.add_argument("--rebuild", action="store_true", help="用本地缓存重建 movies_zh.csv")
    parser.add_argument("--cache", help="TMDB 记录缓存 JSON 路径，--rebuild 时必填")
    args = parser.parse_args()
    directory = Path(args.directory)
    if args.rebuild:
        if not args.cache:
            parser.error("--rebuild 需要同时指定 --cache")
        rebuild(directory, args.cache)
    else:
        verify(directory)
    return 0


if __name__ == "__main__":
    sys.exit(main())

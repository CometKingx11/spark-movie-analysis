import argparse
import csv
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from dotenv import load_dotenv

from db import import_ranking


ROOT = Path(__file__).resolve().parent
JOB = ROOT / "spark_jobs" / "popular_movies.py"
INPUT = "hdfs://node01:9000/bishe/Movie_cxy/raw/ml-latest-small"
HDFS_RUNS = "hdfs://node01:9000/bishe/Movie_cxy/runs"
HDFS = "/export/servers/hadoop-3.3.0/bin/hdfs"
REMOTE = "/export/Movie_cxy"
SPARK = "/export/servers/spark-3.5.1/bin/spark-submit"
PYTHON = "/usr/local/bin/python3.12"


def new_run_id(prefix):
    return f"{prefix}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"


def code_hash(artifacts, job):
    # 对实际提交的入口快照与依赖包计算摘要，允许源码后续更新后仍可验证历史批次。
    digest = hashlib.sha256((artifacts / job.name).read_bytes())
    archive = artifacts / "spark_modules.zip"
    if archive.is_file():
        digest.update(archive.read_bytes())
    return digest.hexdigest()


def run_spark(run_id, artifacts, job=JOB, job_args=(), job_modules=(), capture_events=False):
    target = os.getenv("SSH_TARGET", "root@192.168.121.160")
    key = Path(os.getenv("SSH_KEY", "~/.ssh/id_rsa_pyspark")).expanduser()
    ssh_options = [
        "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
    ]
    remote_code = f"{REMOTE}/code/{run_id}"
    remote_export = f"{REMOTE}/export/{run_id}"
    output = f"{HDFS_RUNS}/{run_id}"
    job_snapshot = artifacts / job.name
    job_snapshot.write_bytes(job.read_bytes())
    archive = artifacts / "spark_modules.zip"
    if job_modules:
        with ZipFile(archive, "w") as bundle:
            for module in job_modules:
                bundle.write(module, arcname=module.name)
    code_sha256 = code_hash(artifacts, job)

    ssh = ["ssh", *ssh_options, target]
    scp = ["scp", *ssh_options]
    subprocess.run([*ssh, shlex.join(["mkdir", remote_code])], check=True)
    subprocess.run([*scp, str(job_snapshot), f"{target}:{remote_code}/{job.name}"], check=True)
    if job_modules:
        subprocess.run([*scp, str(archive), f"{target}:{remote_code}/{archive.name}"], check=True)

    # Driver 和 executor 都在 YARN 侧运行，分别配置虚拟机上的 Python 解释器。
    spark_command = [
        SPARK, "--master", "yarn", "--deploy-mode", "cluster",
        "--name", f"Movie_cxy-{run_id}",
        "--driver-memory", "512m", "--executor-memory", "512m",
        "--num-executors", "1", "--executor-cores", "1",
        "--conf", "spark.dynamicAllocation.enabled=false",
        "--conf", "spark.driver.memoryOverhead=128",
        "--conf", "spark.executor.memoryOverhead=128",
        "--conf", "spark.yarn.maxAppAttempts=1",
        "--conf", "spark.sql.shuffle.partitions=2",
        "--conf", f"spark.yarn.appMasterEnv.PYSPARK_PYTHON={PYTHON}",
        "--conf", f"spark.executorEnv.PYSPARK_PYTHON={PYTHON}",
    ]
    if job_modules:
        spark_command.extend(["--py-files", f"{remote_code}/{archive.name}"])
    commands = []
    if capture_events:
        events_path = f"{output}-events"
        commands.append([HDFS, "dfs", "-mkdir", events_path])
        spark_command.extend([
            "--conf", "spark.eventLog.enabled=true",
            "--conf", f"spark.eventLog.dir={events_path}",
        ])
    spark_command.extend([f"{remote_code}/{job.name}", INPUT, output, run_id, code_sha256, *job_args])
    commands.extend([
        spark_command,
        ["mkdir", remote_export],
        [HDFS, "dfs", "-get", output, f"{remote_export}/batch"],
    ])
    if capture_events:
        commands.append([HDFS, "dfs", "-get", events_path, f"{remote_export}/events"])
    # Spark 提交失败就停止远程脚本，只有成功导出到独立批次目录后才回传本机。
    remote_script = "set -e\n" + "\n".join(shlex.join(command) for command in commands) + "\n"
    log = artifacts / "submit.log"
    print(f"Submitting {run_id}. Log: {log}", flush=True)
    with log.open("wb") as stream:
        subprocess.run([*ssh, "bash -s"], input=remote_script.encode(), stdout=stream, stderr=subprocess.STDOUT, check=True)
    subprocess.run([*scp, "-r", f"{target}:{remote_export}/batch", str(artifacts)], check=True)
    if capture_events:
        subprocess.run([*scp, "-r", f"{target}:{remote_export}/events", str(artifacts)], check=True)


def read_result(directory):
    # 只读取带 Spark 提交标记的输出。未完成的分片不能进入验证和入库。
    if not (directory / "_SUCCESS").is_file():
        raise ValueError(f"Missing Spark completion marker: {directory}")
    return [
        json.loads(line)
        for part in sorted(directory.glob("part-*.json"))
        for line in part.read_text(encoding="utf-8").splitlines()
        if line
    ]


def verify_ranking(run_id, artifacts, reference, job=JOB):
    batch = artifacts / "batch"
    manifests = read_result(batch / "manifest")
    if len(manifests) != 1 or manifests[0]["run_id"] != run_id:
        raise ValueError("Spark manifest does not match the batch ID.")
    manifest = manifests[0]
    if manifest["code_sha256"] != code_hash(artifacts, job):
        raise ValueError("Spark manifest does not match the submitted code snapshot.")
    rows = read_result(batch / "popular_movies")

    with (reference / "movies.csv").open(encoding="utf-8-sig", newline="") as source:
        titles = {int(row["movieId"]): row["title"] for row in csv.DictReader(source)}
    translated = {}
    if manifest.get("format_version", 1) >= 2:
        with (reference / "movies_zh.csv").open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source):
                movie_id = int(row["movieId"])
                title = (row["titleZh"] or "").strip(" ")
                if title:
                    translated[movie_id] = min(title, translated.get(movie_id, title))
    counts = {}
    totals = {}
    with (reference / "ratings.csv").open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            movie_id = int(row["movieId"])
            if movie_id in titles:
                counts[movie_id] = counts.get(movie_id, 0) + 1
                totals[movie_id] = totals.get(movie_id, 0) + float(row["rating"])

    # 用本机 CSV 独立重算排序和均分，避免只靠清单就接受内容错误的结果。
    top_ids = sorted(counts, key=lambda movie_id: (-counts[movie_id], movie_id))[:10]
    if [row["movieId"] for row in rows] != top_ids:
        raise ValueError("Spark ranking differs from the Windows CSV ranking.")
    for row, movie_id in zip(rows, top_ids, strict=True):
        if (
            row["title"] != titles[movie_id]
            or row["rating_count"] != counts[movie_id]
            or not math.isclose(row["average_rating"], totals[movie_id] / counts[movie_id], abs_tol=1e-9)
            or row.get("title_zh") != translated.get(movie_id)
        ):
            raise ValueError(f"Spark result differs from the Windows CSV for movie {movie_id}.")

    return manifest, rows


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="Submit and import the Spark popular movies ranking.")
    parser.add_argument("--import-run", help="Validate and import an existing batch from artifacts.")
    args = parser.parse_args()
    reference = Path(os.environ["MOVIELENS_REFERENCE_DIR"])
    for filename in ("movies.csv", "ratings.csv"):
        if not (reference / filename).is_file():
            parser.error(f"Missing reference CSV: {reference / filename}")

    run_id = args.import_run or new_run_id("popular")
    if not re.fullmatch(r"popular-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}", run_id):
        parser.error("Invalid batch ID.")
    artifacts = ROOT / "artifacts" / run_id
    if args.import_run is None:
        artifacts.mkdir(parents=True)
        run_spark(run_id, artifacts)
    manifest, rows = verify_ranking(run_id, artifacts, reference)
    imported = import_ranking(manifest, rows)
    print(f"{'Imported' if imported else 'Already imported'} {run_id} ({manifest['application_id']}). Verified {len(rows)} ranked movies.")


if __name__ == "__main__":
    main()

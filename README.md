# 基于 Spark 的电影数据分析

系统读取 MovieLens 数据，在 Spark/YARN 上完成十一项分析和 ALS 推荐。Windows 校验 Spark 结果后按批次导入 MySQL，由 Flask 和本地 ECharts 展示。

| 页面 | 功能 |
| --- | --- |
| 数据概览 | 电影、评分和用户总量，热门电影 Top 10 |
| 电影与评分 | 高分榜、类型、上映年份、UTC 评分时间、常见标签和评分分布 |
| 用户洞察 | 按用户查看评分行为和所属群体，跳转至该用户的推荐，查看两项相关性和 K-means 实验 |
| 个性化推荐 | 已有用户的 Top 5 未评分电影（候选评分次数不少于 5，按置信度收缩后的分数排序）、该用户的历史偏好对照与逐条推荐理由、ALS 评分误差和 Top 5 排序对照 |
| 电影目录 | 按中文名和原名检索、按类型筛选、分页、类型和评分信息 |
| 电影详情 | 点击榜单或目录中的片名，从右侧抽屉查看评分分布与用户常见标签 |

## 在 Windows 运行

批次结果已经导入 MySQL 时，只需要本机 MySQL 在运行。**虚拟机和 HDFS/YARN 都不用启动**：五个视图和四个接口只读 MySQL，关掉虚拟机后功能完全不变。在项目目录执行：

```powershell
.\.venv\Scripts\python.exe -m flask --app app run --port 5000
```

然后访问 `http://127.0.0.1:5000/`。

只有“提交新批次”需要集群（SSH 登录 `node01` 加运行中的 HDFS/YARN）；`--import-run` 重新导入已有批次、`verify_acceptance.py` 验收都只读本地 `artifacts/` 和参考 CSV，同样不需要虚拟机。

从零部署才需要 Python 3.12 和本机 MySQL。使用 `.env.example` 创建 `.env`，填写本机 MySQL 连接信息、SSH 入口和 Windows 参考 CSV 路径。默认库名为 `spark_movie_cxy`，也可通过 `MYSQL_DATABASE` 指定独立的库名。先在 MySQL 中建库，导入脚本会创建结果表。

```sql
CREATE DATABASE spark_movie_cxy CHARACTER SET utf8mb4;
```

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_analysis.py
.\.venv\Scripts\python.exe -m flask --app app run --port 5000
```

`run_analysis.py` 提交完整批次。排查阶段可以使用 `--stage stats` 单跑八项基础统计，或用 `--stage users` 同时计算相关性和聚类。页面优先读取最新完整批次。旧的 `run_popular_movies.py` 可以继续单独验证热门榜链路。

已经回传到 Windows 的批次可用 `run_analysis.py --import-run <run_id>` 重新核对和导入。重复导入不会新增同一批次。数据校验和片名回退规则见 [实验与验收记录](docs/实验与验收记录.md)。

### 本地单独重跑 Spark 作业时的环境前提

PySpark 由集群提供，因此不在 `requirements.txt` 里。如果要在 Windows 上用 `local[*]` 单独跑 `spark_jobs/analysis.py`，还需要：

- 安装 `pyspark==3.5.1`，并确认 `setuptools` 已安装——Python 3.12 不再自带 `distutils`，`pyspark.ml` 仍会导入它，缺了会在 `import user_analysis` 处报 `ModuleNotFoundError`；
- `SPARK_HOME` 必须指向实际存在的 PySpark 安装目录（环境里残留的旧路径会让 `launch_gateway` 直接报 `WinError 2`）；
- `HADOOP_HOME` 指向带 `winutils.exe` 的 Hadoop Windows 运行目录，否则写文件阶段会缺 `winutils`；
- 提交参数与集群保持一致（`spark.sql.shuffle.partitions=2`），否则默认 200 个分区会让统计阶段慢一个数量级。

中文片名映射 `movies_zh.csv` 由 `scripts/build_movies_zh.py` 校验或重建，`--verify` 会打印覆盖率与 SHA-256，便于和批次清单里的 `reference_sha256` 对照。

## 从备份恢复并验收

将已验证的完整批次目录复制到 `artifacts/<run_id>/`，保留 `batch/`、提交时的 `analysis.py` 和 `spark_modules.zip`，并配置原始参考 CSV 目录。使用已有批次恢复时，执行导入和启动命令即可。

```powershell
.\.venv\Scripts\python.exe run_analysis.py --import-run <run_id>
.\.venv\Scripts\python.exe -m flask --app app run --port 5000
```

运行以下命令可复验空库恢复、重复导入及查询接口。脚本需要创建和删除临时库的权限，会自动清理本次创建的验收库。

```powershell
.\.venv\Scripts\python.exe verify_acceptance.py <run_id>
```

## 部署位置与批次

- HDFS 输入为 `hdfs://node01:9000/bishe/Movie_cxy/raw/ml-latest-small/`，输出为 `hdfs://node01:9000/bishe/Movie_cxy/runs/<run_id>/`。
- `node01` 在 `/export/Movie_cxy/code/<run_id>/` 接收作业，在 `/export/Movie_cxy/export/<run_id>/` 导出结果。
- Windows 的 `artifacts/<run_id>/` 保留提交日志、实际提交的代码、Spark 原始结果和经核对的批次信息。新版分析批次的 `events/` 另外保存 Spark 事件日志，可用于核对执行器、阶段、任务和耗时。
- MySQL 在同一事务里导入批次、榜单、电影目录表和分析数据。页面上的分析、目录、推荐通过运行批次绑定。目录检索走 `movie_catalog` 表的 SQL 过滤与分页，早期没有该表数据的批次会自动退回 `analysis_results` 里的 JSON 指标。
- JSON 接口带 ETag 与 gzip，批次结果在进程内缓存，重复请求不再重新查询与编码。
- 环境版本、配置文件和集群资源见 [集群环境](docs/集群环境.md)。
- 端到端数据流见[系统流程图](docs/系统流程图.md)。

## 查询接口

| 接口 | 返回内容 |
| --- | --- |
| `GET /api/analysis?run=<run_id>` | 概览、八项统计、相关性、聚类和 ALS 评价 |
| `GET /api/popular-movies` | 当前展示批次的热门榜 |
| `GET /api/recommendations/<user_id>?run=<run_id>` | 已有用户的 5 部未评分电影 |
| `GET /api/catalog?run=<run_id>&q=<片名>&genre=<类型>&page=1` | 按中英文名和类型筛选的电影目录 |
| `GET /api/movies/<movie_id>?run=<run_id>` | 单片的中英文名、年份、类型、评分分布与常见标签 |
| `GET /api/users/<user_id>/preferences?run=<run_id>` | 该用户最常看的类型与历史高分电影 |

查询参数 `run` 省略时使用当前展示批次。ECharts 发行文件和许可保存在 `static/vendor/`。Git 提交使用描述阶段成果的中文标题。

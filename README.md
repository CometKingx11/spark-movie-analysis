# 基于 Spark 的电影数据分析

系统读取 MovieLens 数据，在 Spark/YARN 上完成十一项分析和 ALS 推荐。Windows 校验 Spark 结果后按批次导入 MySQL，由 Flask 和本地 ECharts 展示。

| 页面 | 功能 |
| --- | --- |
| 数据概览 | 电影、评分和用户总量，热门电影 Top 10 |
| 电影与评分 | 高分榜、类型、上映年份、UTC 评分时间、常见标签和评分分布 |
| 用户洞察 | 按用户查看评分行为和所属群体，跳转至该用户的推荐，查看两项相关性和 K-means 实验 |
| 个性化推荐 | 已有用户的 Top 5 未评分电影、ALS 评分误差和 Top 5 排序对照 |
| 电影目录 | 按中文名和原名检索、分页、类型和评分信息 |

## 在 Windows 运行

已导入完整批次时，在项目目录执行以下命令，然后访问 `http://127.0.0.1:5000/`。

```powershell
.\.venv\Scripts\python.exe -m flask --app app run --port 5000
```

新环境需要 Python 3.12、可访问的本机 MySQL、到 `node01` 的 SSH 登录权限，以及运行中的 HDFS/YARN。使用 `.env.example` 创建 `.env`，填写本机 MySQL 连接信息、SSH 入口和 Windows 参考 CSV 路径。默认库名为 `spark_movie_cxy`，也可通过 `MYSQL_DATABASE` 指定独立的库名。先在 MySQL 中建库，导入脚本会创建结果表。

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
- MySQL 在同一事务里导入批次、榜单和分析数据。页面上的分析、目录、推荐通过运行批次绑定。
- 环境版本、配置文件和集群资源见 [集群环境](docs/集群环境.md)。
- 端到端数据流见[系统流程图](docs/系统流程图.md)。

## 查询接口

| 接口 | 返回内容 |
| --- | --- |
| `GET /api/analysis?run=<run_id>` | 概览、八项统计、相关性、聚类和 ALS 评价 |
| `GET /api/popular-movies` | 当前展示批次的热门榜 |
| `GET /api/recommendations/<user_id>?run=<run_id>` | 已有用户的 5 部未评分电影 |
| `GET /api/catalog?run=<run_id>&q=<片名>&page=1` | 按中英文名搜索的电影目录 |

查询参数 `run` 省略时使用当前展示批次。ECharts 发行文件和许可保存在 `static/vendor/`。Git 提交使用描述阶段成果的中文标题。

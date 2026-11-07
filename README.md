# 基于 Spark 的电影数据分析

第一阶段实现 MovieLens 热门榜。按评分次数降序取前十，次数相同时按电影 ID 升序，均分显示两位小数。Spark 在 YARN 上计算，Windows 验证并导入 MySQL，Flask 和 ECharts 提供展示。

## 在 Windows 运行

在项目目录执行。首次运行需已有可访问的本机 MySQL 库 `spark_movie_cxy`，并在 `.env` 中填写连接信息。可以从 `.env.example` 复制配置模板。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_popular_movies.py
.\.venv\Scripts\python.exe -m flask --app app run --port 5000
```

浏览器访问 `http://127.0.0.1:5000/`。接口为 `GET /api/popular-movies`。

## 路径与批次

- HDFS 输入位于 `/bishe/Movie_cxy/raw/ml-latest-small/`，输出位于 `/bishe/Movie_cxy/runs/<run_id>/`。
- `node01` 在 `/export/Movie_cxy/code/<run_id>/` 接收作业，在 `/export/Movie_cxy/export/<run_id>/` 导出结果。
- Windows 的 `artifacts/<run_id>/` 保留提交日志、实际提交的代码、Spark 榜单和批次信息。
- 导入前会使用 Windows 原始 CSV 独立核对十条记录的顺序、评分次数和均分。同一批次可用 `python run_popular_movies.py --import-run <run_id>` 重新验证和导入。

页面使用本地 Apache ECharts 发行文件，可离线渲染。许可文件与发行文件位于 `static/vendor/`。

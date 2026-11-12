from flask import Flask, jsonify, render_template, request

from db import latest_analysis, latest_ranking


app = Flask(__name__)
OVERVIEW_METRICS = (
    "overview", "popular", "high_rated", "genres", "years", "rating_time",
    "user_behavior", "tags", "rating_distribution", "correlations", "clustering", "als",
)


@app.get("/")
def index():
    # 有完整概览时使用分析界面，只导入了热门榜时保留单榜入口。
    snapshot = latest_analysis(metrics=("overview",))
    if snapshot["run_id"]:
        return render_template("analysis.html", analysis=snapshot)
    return render_template("index.html", ranking=latest_ranking())


@app.get("/api/popular-movies")
def popular_movies():
    snapshot = latest_analysis(metrics=("popular",))
    if snapshot["run_id"]:
        movies = [
            {"rank_number": rank, "movie_id": row["movieId"], "title": row["title"],
             "title_zh": row.get("title_zh"), "rating_count": row["rating_count"],
             "average_rating": row["average_rating"]}
            for rank, row in enumerate(snapshot["metrics"]["popular"], start=1)
        ]
        return jsonify(run_id=snapshot["run_id"], application_id=snapshot["application_id"], movies=movies)
    return jsonify(latest_ranking())


@app.get("/api/analysis")
def analysis():
    # 首页把运行批次交给浏览器，后续图表和查询都能读取同一快照。
    snapshot = latest_analysis(request.args.get("run"), OVERVIEW_METRICS)
    if not snapshot["run_id"]:
        return jsonify(error="未找到该分析批次。"), 404
    return jsonify(snapshot)


@app.get("/api/recommendations/<user_id>")
def recommendations(user_id):
    user_id = user_id.lstrip("0")
    if not (user_id.isascii() and user_id.isdecimal() and len(user_id) <= 10):
        return jsonify(error="请输入有效的正整数用户编号。"), 400
    user_id = int(user_id)
    snapshot = latest_analysis(request.args.get("run"), ("overview", "recommendations"))
    if not snapshot["run_id"]:
        return jsonify(error="未找到该分析批次。"), 404
    if "recommendations" not in snapshot["metrics"]:
        return jsonify(error="此批次尚未包含推荐结果。"), 404
    movies = snapshot["metrics"].get("recommendations", {}).get(str(user_id))
    if movies is None:
        return jsonify(error="未找到该用户的推荐，请输入已有的 MovieLens 用户编号。"), 404
    if any("rating_count" not in row for row in movies):
        # 早期批次的推荐条目只包含片名和预测分，从同批目录补齐展示字段。
        catalog = latest_analysis(snapshot["run_id"], ("catalog",))["metrics"].get("catalog", [])
        catalog_by_id = {row["movieId"]: row for row in catalog}
        movies = [
            {**row, **{key: catalog_by_id.get(row["movieId"], {}).get(key) for key in ("genres", "rating_count")}}
            for row in movies
        ]
    return jsonify(run_id=snapshot["run_id"], user_id=user_id, movies=movies)


@app.get("/api/catalog")
def catalog():
    snapshot = latest_analysis(request.args.get("run"), ("overview", "catalog"))
    if not snapshot["run_id"]:
        return jsonify(error="未找到该分析批次。"), 404
    movies = snapshot["metrics"].get("catalog")
    if movies is None:
        return jsonify(error="此批次尚未包含电影目录。"), 404
    # 先按原名和中文片名做不区分大小写的匹配，再限制页码并切片。
    query = request.args.get("q", "").strip().casefold()[:100]
    if query:
        movies = [row for row in movies
                  if query in row["title"].casefold() or query in (row.get("title_zh") or "").casefold()]
    # 限制每页返回量，并保留原有调用方省略参数时的 20 条默认值。
    page_size = request.args.get("page_size", 20, type=int)
    if page_size not in (10, 20, 50, 100):
        page_size = 20
    pages = max(1, (len(movies) + page_size - 1) // page_size)
    page = min(pages, max(1, request.args.get("page", 1, type=int)))
    start = (page - 1) * page_size
    return jsonify(run_id=snapshot["run_id"], total=len(movies), page=page, pages=pages,
                   movies=movies[start:start + page_size])

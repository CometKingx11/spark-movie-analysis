import gzip
import hashlib
import json
import re

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from db import catalog_page, latest_analysis, latest_ranking, movie_detail, user_preference


app = Flask(__name__)
OVERVIEW_METRICS = (
    "overview", "popular", "high_rated", "genres", "years", "rating_time",
    "user_behavior", "tags", "rating_distribution", "correlations", "clustering", "als",
)
# 批次结果入库后不再变化，把编码好的 JSON 留在进程内，省掉重复的查询、反序列化与编码。
# 上限很小：正常只用到当前批次，导入新批次后旧键会随清理淘汰。
_JSON_CACHE = {}
_JSON_CACHE_LIMIT = 6


def json_body(payload):
    # ensure_ascii=False 让中文按 UTF-8 原样输出，比 \uXXXX 转义更短。
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def json_payload(payload):
    return Response(json_body(payload), mimetype="application/json")


def cached_payload(key, payload):
    body = _JSON_CACHE.get(key)
    if body is None:
        body = json_body(payload)
        if len(_JSON_CACHE) >= _JSON_CACHE_LIMIT:
            _JSON_CACHE.clear()
        _JSON_CACHE[key] = body
    return Response(body, mimetype="application/json")


@app.after_request
def compress_and_revalidate(response):
    """给 JSON 响应加 ETag 协商与 gzip 压缩；模板页和错误页原样返回。"""
    if response.mimetype != "application/json" or response.status_code != 200:
        return response
    body = response.get_data()
    response.set_etag(hashlib.sha256(body).hexdigest()[:32])
    response.headers.setdefault("Cache-Control", "private, max-age=60")
    response.vary.add("Accept-Encoding")
    response = response.make_conditional(request)
    if response.status_code == 304:
        return response
    # 小响应压缩收益不明显，反而多一次编码开销。
    if len(body) >= 1024 and "gzip" in request.accept_encodings:
        compressed = gzip.compress(body, 6, mtime=0)
        response.set_data(compressed)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(compressed))
    return response


API_ERROR_MESSAGES = {400: "请求参数有误。", 404: "未找到该接口。", 405: "不支持该请求方法。"}


@app.errorhandler(HTTPException)
def api_error(error):
    """接口一律返回 JSON 错误，前端不必再靠 content-type 猜 HTML 错误页。"""
    if not request.path.startswith("/api/"):
        return error
    message = API_ERROR_MESSAGES.get(error.code)
    if message is None:
        message = "服务器内部错误，请稍后重试。" if error.code >= 500 else error.description
    return jsonify(error=message), error.code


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
        return json_payload(dict(
            run_id=snapshot["run_id"], application_id=snapshot["application_id"], movies=movies,
        ))
    return json_payload(latest_ranking())


@app.get("/api/analysis")
def analysis():
    # 首页把运行批次交给浏览器，后续图表和查询都能读取同一快照。
    snapshot = latest_analysis(request.args.get("run"), OVERVIEW_METRICS)
    if not snapshot["run_id"]:
        return jsonify(error="未找到该分析批次。"), 404
    return cached_payload((snapshot["run_id"], OVERVIEW_METRICS), snapshot)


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
    return json_payload(dict(run_id=snapshot["run_id"], user_id=user_id, movies=movies))


@app.get("/api/catalog")
def catalog():
    snapshot = latest_analysis(request.args.get("run"), ("overview",))
    if not snapshot["run_id"]:
        return jsonify(error="未找到该分析批次。"), 404
    run_id = snapshot["run_id"]
    query = request.args.get("q", "").strip().casefold()[:100]
    # 类型来自 MovieLens 的英文代号（如 Sci-Fi、Film-Noir）；其余字符一律丢弃，
    # 避免把通配符或引号带进 SQL。
    genre = request.args.get("genre", "").strip()[:32]
    if genre and not re.fullmatch(r"[A-Za-z][A-Za-z0-9 -]{0,31}", genre):
        genre = ""
    page_size = request.args.get("page_size", 20, type=int)
    if page_size not in (10, 20, 50, 100):
        page_size = 20
    page = request.args.get("page", 1, type=int) or 1
    # 正常路径由 MySQL 完成过滤与分页；只有目录表还没有数据的早期批次才退回 JSON 指标。
    paged = catalog_page(run_id, query, page, page_size, genre)
    if paged is not None:
        return json_payload(paged)
    movies = latest_analysis(run_id, ("catalog",))["metrics"].get("catalog")
    if movies is None:
        return jsonify(error="此批次尚未包含电影目录。"), 404
    if query:
        movies = [row for row in movies
                  if query in row["title"].casefold() or query in (row.get("title_zh") or "").casefold()]
    if genre:
        movies = [row for row in movies if genre in (row.get("genres") or "").split("|")]
    pages = max(1, (len(movies) + page_size - 1) // page_size)
    page = min(pages, max(1, page))
    start = (page - 1) * page_size
    return json_payload(dict(run_id=run_id, total=len(movies), page=page, pages=pages, genre=genre,
                             movies=movies[start:start + page_size]))


def resolve_run_id():
    """确认批次存在后再返回；未指定批次时取最新的完整批次。"""
    return latest_analysis(request.args.get("run"), ("overview",))["run_id"]


@app.get("/api/movies/<int:movie_id>")
def movie(movie_id):
    """单片详情：基础信息 + 0.5～5.0 的评分分布 + 常见标签，供详情抽屉使用。"""
    run_id = resolve_run_id()
    if not run_id:
        return jsonify(error="未找到该分析批次。"), 404
    detail = movie_detail(run_id, movie_id)
    if detail is None:
        return jsonify(error="未找到这部电影，它可能不在当前批次的目录中。"), 404
    return json_payload(dict(run_id=run_id, **detail))


@app.get("/api/users/<user_id>/preferences")
def preferences(user_id):
    """用户历史偏好：最常看的类型与历史高分电影，用来和 Top 5 推荐对照。"""
    user_id = user_id.lstrip("0")
    if not (user_id.isascii() and user_id.isdecimal() and len(user_id) <= 10):
        return jsonify(error="请输入有效的正整数用户编号。"), 400
    user_id = int(user_id)
    run_id = resolve_run_id()
    if not run_id:
        return jsonify(error="未找到该分析批次。"), 404
    profile = user_preference(run_id, user_id)
    if profile is None:
        return jsonify(error="此批次没有该用户的评分记录。"), 404
    return json_payload(dict(run_id=run_id, user_id=user_id, **profile))

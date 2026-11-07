from flask import Flask, jsonify, render_template

from db import latest_analysis, latest_ranking


app = Flask(__name__)


@app.get("/")
def index():
    return render_template("index.html", ranking=latest_ranking())


@app.get("/api/popular-movies")
def popular_movies():
    return jsonify(latest_ranking())


@app.get("/api/analysis")
def analysis():
    return jsonify(latest_analysis())

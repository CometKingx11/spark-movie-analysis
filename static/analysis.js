const dashboard = document.querySelector("#dashboard");
const run = dashboard.dataset.run;
const byId = (id) => document.getElementById(id);
const number = (value, digits = 0) => value == null ? "—" : Number(value).toFixed(digits);
const percent = (value) => value == null ? "—" : (value * 100).toFixed(2) + "%";
const title = (movie) => movie.title_zh || movie.title;
const color = "#237e73";
const rendered = new Set();
const charts = new Map();
let metrics;
let catalogPage = 1;
let catalogQuery = "";
let catalogRequest = 0;
let recommendRequest = 0;

async function api(path, params = {}) {
  const search = new URLSearchParams({run, ...params});
  const response = await fetch(path + "?" + search);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "读取数据失败。");
  return result;
}

function draw(id, options) {
  const element = byId(id);
  if (!charts.has(id)) charts.set(id, echarts.init(element));
  charts.get(id).setOption({
    color: [color, "#ad7443", "#5475a8"],
    animation: false,
    textStyle: {color: "#315451"},
    grid: {left: 55, right: 28, top: 22, bottom: 45},
    tooltip: {trigger: "axis", renderMode: "richText"},
    ...options,
  }, {notMerge: true});
}

function showTable(id, columns, rows) {
  const table = document.createElement("table");
  const headers = table.createTHead().insertRow();
  for (const label of columns) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    headers.append(cell);
  }
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    }
  }
  byId(id).replaceChildren(table);
}

function movieName(movie) {
  const name = document.createElement("span");
  name.textContent = title(movie);
  if (movie.title_zh && movie.title !== movie.title_zh) {
    const original = document.createElement("small");
    original.className = "original-title";
    original.textContent = movie.title;
    name.append(original);
  }
  return name;
}

function horizontalBars(id, labels, values, formatter) {
  draw(id, {
    grid: {left: 8, right: 48, top: 6, bottom: 28, containLabel: true},
    xAxis: {type: "value"},
    yAxis: {
      type: "category", inverse: true, data: labels,
      axisLabel: {width: window.innerWidth < 650 ? 95 : 200, overflow: "truncate"},
    },
    tooltip: {trigger: "axis", renderMode: "richText", formatter},
    series: [{type: "bar", data: values, label: {show: true, position: "right"}}],
  });
}

function lineChart(id, labels, values, name, formatter) {
  draw(id, {
    xAxis: {type: "category", data: labels, axisLabel: {hideOverlap: true}},
    yAxis: {type: "value", minInterval: 1},
    tooltip: {trigger: "axis", renderMode: "richText", formatter},
    series: [{type: "line", name, data: values, showSymbol: false, areaStyle: {opacity: 0.08}}],
  });
}

function ranking(chartId, tableId, movies, metric) {
  horizontalBars(chartId, movies.map(title), movies.map((row) => (
    metric === "rating_count" ? row.rating_count : Number(number(row.average_rating, 3))
  )), ([point]) => {
    const row = movies[point.dataIndex];
    return title(row) + "\n评分次数 " + row.rating_count + "\n平均评分 " + number(row.average_rating, 2);
  });
  showTable(tableId, ["名次", "电影", "评分次数", "平均评分"],
    movies.map((row, index) => [index + 1, movieName(row), row.rating_count, number(row.average_rating, 2)]));
}

function renderFilms() {
  ranking("high-chart", "high-table", metrics.high_rated, "average_rating");
  horizontalBars("genre-chart", metrics.genres.map((row) => row.label), metrics.genres.map((row) => row.movie_count),
    ([point]) => {
      const row = metrics.genres[point.dataIndex];
      return row.label + "\n电影数 " + row.movie_count + "\n评分次数 " + row.rating_count
        + "\n平均评分 " + number(row.average_rating, 2);
    });
  const distribution = metrics.rating_distribution;
  draw("distribution-chart", {
    xAxis: {type: "category", data: distribution.map((row) => number(row.rating, 1))},
    yAxis: {type: "value", minInterval: 1},
    tooltip: {
      trigger: "axis", renderMode: "richText",
      formatter: ([point]) => {
        const row = distribution[point.dataIndex];
        return number(row.rating, 1) + " 分\n" + row.count + " 条 · " + percent(row.count / metrics.overview.ratings);
      },
    },
    series: [{type: "bar", data: distribution.map((row) => row.count)}],
  });
  byId("year-note").textContent = "无法识别上映年份的 " + metrics.overview.unknown_year + " 部电影单独计数。";
  lineChart("year-chart", metrics.years.map((row) => row.year), metrics.years.map((row) => row.movie_count), "电影数量",
    ([point]) => {
      const row = metrics.years[point.dataIndex];
      return row.year + " 年\n电影数 " + row.movie_count + "\n评分次数 " + row.rating_count
        + "\n平均评分 " + number(row.average_rating, 2);
    });

  const weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  const hours = Array.from({length: 24}, (_, index) => String(index).padStart(2, "0"));
  const counts = new Map(metrics.rating_time.heatmap.map((row) => [row.weekday + ":" + row.hour, row.count]));
  const cells = weekdays.flatMap((_, day) => hours.map((_, hour) => [hour, day, counts.get(day + ":" + hour) || 0]));
  draw("heat-chart", {
    grid: {left: 60, right: 25, top: 15, bottom: 70},
    tooltip: {
      trigger: "item", renderMode: "richText",
      formatter: ({data}) => weekdays[data[1]] + " " + hours[data[0]] + ":00 UTC · " + data[2] + " 条",
    },
    xAxis: {type: "category", data: hours},
    yAxis: {type: "category", data: weekdays, inverse: true},
    visualMap: {min: 0, max: Math.max(...cells.map((cell) => cell[2])), orient: "horizontal", left: "center", bottom: 2,
      inRange: {color: ["#edf5f1", "#67b1a4", "#175b50"]}},
    series: [{type: "heatmap", data: cells}],
  });
  lineChart("month-chart", metrics.rating_time.monthly.map((row) => row.month),
    metrics.rating_time.monthly.map((row) => row.count), "每月评分次数");
  showTable("tags-table", ["名次", "标签", "出现次数"], metrics.tags.map((row, index) => [index + 1, row.tag, row.count]));
}

function renderUsers() {
  const behavior = byId("behavior-user");
  for (const row of metrics.user_behavior) behavior.add(new Option(row.userId, row.userId));
  function showBehavior() {
    const row = metrics.user_behavior.find((user) => user.userId === Number(behavior.value));
    if (!row) return;
    showTable("behavior-table", ["评分次数", "平均评分", "最高评分", "最低评分", "评分方差"],
      [[row.rating_count, number(row.average_rating, 2), row.max_rating, row.min_rating, number(row.variance, 3)]]);
  }
  behavior.addEventListener("change", showBehavior);
  showBehavior();

  const selector = byId("correlation-select");
  if (!metrics.correlations) {
    selector.disabled = true;
    byId("correlation-summary").textContent = "此批次尚未包含相关性与聚类结果。";
    return;
  }
  function showCorrelation() {
    const group = metrics.correlations[selector.value];
    const xLabel = selector.value === "user_activity" ? "评分次数" : "标签数";
    byId("correlation-summary").textContent = "样本量 " + group.sample_size.toLocaleString()
      + " · Spearman " + number(group.spearman, 3) + " · Pearson " + number(group.pearson, 3)
      + "。相关系数描述关联程度。";
    draw("correlation-chart", {
      grid: {left: 55, right: 28, top: 30, bottom: 55},
      xAxis: {type: "value", name: xLabel, nameLocation: "middle", nameGap: 30},
      yAxis: {type: "value", min: 0.5, max: 5, name: "平均评分"},
      tooltip: {trigger: "item", renderMode: "richText", formatter: ({data}) => (
        "编号 " + data[2] + "\n" + xLabel + " " + data[0] + "\n平均评分 " + number(data[1], 2)
      )},
      series: [{type: "scatter", symbolSize: group.sample_size > 1000 ? 5 : 7, itemStyle: {opacity: .42},
        data: group.points.map((row) => [row[group.x], row[group.y], row.userId ?? row.movieId])}],
    });
  }
  selector.addEventListener("change", showCorrelation);
  showCorrelation();

  const cluster = metrics.clustering;
  byId("cluster-note").textContent = "选定 K = " + cluster.selected_k + " · 轮廓系数 "
    + number(cluster.silhouette, 3) + " · " + cluster.sample_size + " 名用户。各 K 值用两个随机种子复跑。";
  horizontalBars("cluster-chart", cluster.groups.map((row) => "群体 " + row.group), cluster.groups.map((row) => row.users));
  draw("silhouette-chart", {
    legend: {data: ["平均轮廓系数", "种子 42", "种子 43"]},
    grid: {left: 50, right: 24, top: 42, bottom: 35},
    xAxis: {type: "category", data: cluster.comparison.map((row) => "K=" + row.k)},
    yAxis: {type: "value", min: 0, max: 1},
    series: [{type: "line", name: "平均轮廓系数", data: cluster.comparison.map((row) => row.mean_silhouette)},
      ...[42, 43].map((seed) => ({type: "line", name: "种子 " + seed,
        data: cluster.experiments.filter((row) => row.seed === seed).map((row) => row.silhouette)}))],
  });
  showTable("cluster-table", ["群体", "用户数", "平均评分次数", "平均评分", "平均评分方差"],
    cluster.groups.map((row) => ["群体 " + row.group, row.users, number(row.average_count, 1),
      number(row.average_rating, 2), number(row.average_variance, 3)]));
}

async function loadRecommendations(userId) {
  const request = ++recommendRequest;
  byId("recommend-status").textContent = "正在读取推荐…";
  byId("recommend-table").replaceChildren();
  try {
    const result = await api("/api/recommendations/" + userId);
    if (request !== recommendRequest) return;
    byId("recommend-status").textContent = "用户 " + result.user_id + " 的 " + result.movies.length + " 条推荐";
    showTable("recommend-table", ["名次", "电影", "预测评分"], result.movies.map((row) => [
      row.rank, movieName(row), number(row.display_rating, 2),
    ]));
  } catch (error) {
    if (request === recommendRequest) byId("recommend-status").textContent = error.message;
  }
}

function renderRecommendations() {
  if (!metrics.als) {
    byId("recommend-form").hidden = true;
    byId("recommend-status").textContent = "此批次尚未包含推荐结果。";
    return;
  }
  byId("recommend-form").addEventListener("submit", (event) => {
    event.preventDefault();
    loadRecommendations(byId("recommend-user").value);
  });
  loadRecommendations(byId("recommend-user").value);
  const experiment = metrics.als;
  byId("als-note").textContent = "选定 rank=" + experiment.selected_rank + "，regParam=" + experiment.selected_reg_param
    + "。测试集预测覆盖率 " + percent(experiment.test.coverage)
    + "。基线为训练集电影均分，两者在同一组可预测样本上比较。";
  showTable("als-test", ["测试方法", "RMSE", "MAE", "评价样本数"], [
    ["ALS", number(experiment.test.rmse, 4), number(experiment.test.mae, 4), experiment.test.predicted],
    ["电影均分基线", number(experiment.test.baseline_rmse, 4), number(experiment.test.baseline_mae, 4), experiment.test.predicted],
  ]);
  showTable("als-validation", ["rank", "regParam", "RMSE", "MAE", "预测覆盖率", "训练耗时（秒）"],
    experiment.validation.map((row) => [row.rank, row.reg_param, number(row.rmse, 4), number(row.mae, 4),
      percent(row.coverage), number(row.train_seconds, 1)]));
}

async function loadCatalog() {
  const request = ++catalogRequest;
  byId("catalog-status").textContent = "正在读取电影目录…";
  for (const id of ["catalog-prev", "catalog-next"]) byId(id).disabled = true;
  try {
    const result = await api("/api/catalog", {q: catalogQuery, page: catalogPage});
    if (request !== catalogRequest) return;
    catalogPage = result.page;
    byId("catalog-status").textContent = result.total ? "共 " + result.total.toLocaleString()
      + " 部 · 第 " + result.page + " / " + result.pages + " 页" : "没有找到匹配的电影。";
    byId("catalog-prev").disabled = result.page <= 1;
    byId("catalog-next").disabled = result.page >= result.pages;
    const labels = new Map(metrics.genres.map((row) => [row.genre, row.label]));
    showTable("catalog-table", ["电影", "上映年份", "类型", "评分次数", "平均评分"],
      result.movies.map((row) => [
        movieName(row), row.year ?? "未知", row.genres.split("|").map((genre) => labels.get(genre) || genre).join("、"),
        row.rating_count, number(row.average_rating, 2),
      ]));
  } catch (error) {
    if (request === catalogRequest) {
      byId("catalog-table").replaceChildren();
      byId("catalog-status").textContent = error.message;
    }
  }
}

function renderCatalog() {
  byId("catalog-form").addEventListener("submit", (event) => {
    event.preventDefault();
    catalogQuery = byId("catalog-search").value.trim();
    catalogPage = 1;
    loadCatalog();
  });
  byId("catalog-prev").addEventListener("click", () => { catalogPage -= 1; loadCatalog(); });
  byId("catalog-next").addEventListener("click", () => { catalogPage += 1; loadCatalog(); });
  loadCatalog();
}

const pages = {
  overview: () => ranking("popular-chart", "popular-table", metrics.popular, "rating_count"),
  films: renderFilms, users: renderUsers, recommend: renderRecommendations, catalog: renderCatalog,
};

function showPage(page) {
  if (!Object.hasOwn(pages, page)) page = "overview";
  document.querySelectorAll("[data-view]").forEach((view) => { view.hidden = view.dataset.view !== page; });
  document.querySelectorAll("[data-page]").forEach((button) => {
    if (button.dataset.page === page) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  if (!rendered.has(page)) {
    pages[page]();
    rendered.add(page);
  }
  resizeCharts();
}

function resizeCharts() {
  charts.forEach((chart) => {
    if (chart.getDom().offsetWidth) chart.resize();
  });
}

async function start() {
  try {
    metrics = (await api("/api/analysis")).metrics;
    if (!metrics.overview) throw new Error("此批次暂无分析结果。");
    byId("load-status").hidden = true;
    document.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => {
      location.hash = button.dataset.page;
      window.scrollTo(0, 0);
    }));
    window.addEventListener("hashchange", () => showPage(location.hash.slice(1)));
    window.addEventListener("resize", resizeCharts);
    showPage(location.hash.slice(1));
  } catch (error) {
    byId("load-status").hidden = false;
    byId("load-status").textContent = error.message;
  }
}

start();

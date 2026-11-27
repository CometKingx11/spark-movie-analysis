const dashboard = document.querySelector("#dashboard");
// 导航切换及后续查询始终使用首页指定的批次，避免跨批次混读图表和推荐。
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
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new Error("服务器未返回有效数据，请稍后重试。");
  }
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

function monthlySeries(rows) {
  const indexOf = (month) => Number(month.slice(0, 4)) * 12 + Number(month.slice(5)) - 1;
  const counts = new Map(rows.map(({month, count}) => [indexOf(month), count]));
  if (!counts.size) return [];
  const first = indexOf(rows[0].month);
  const last = indexOf(rows.at(-1).month);
  return Array.from({length: last - first + 1}, (_, offset) => {
    const index = first + offset;
    const month = Math.floor(index / 12) + "-" + String(index % 12 + 1).padStart(2, "0");
    return {month, count: counts.get(index) ?? 0};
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
  const monthly = monthlySeries(metrics.rating_time.monthly);
  lineChart("month-chart", monthly.map((row) => row.month), monthly.map((row) => row.count), "每月评分次数");
  // Flask 进程可能还在使用旧模板。图表容器缺失时，已有明细表仍可独立渲染。
  if (byId("tags-chart")) {
    const topTags = metrics.tags.slice(0, 10);
    horizontalBars("tags-chart", topTags.map((row) => row.tag), topTags.map((row) => row.count),
      ([point]) => point.name + " · " + point.value + " 次");
  }
  showTable("tags-table", ["名次", "标签", "出现次数"], metrics.tags.map((row, index) => [index + 1, row.tag, row.count]));
}

function renderUsers() {
  const behavior = byId("behavior-user");
  const assignments = new Map(metrics.clustering?.assignments.map((row) => [row.userId, row.group]));
  const recommend = byId("behavior-recommend");
  if (metrics.als && metrics.user_behavior.length) {
    recommend.hidden = false;
    recommend.addEventListener("click", () => {
      byId("recommend-user").value = behavior.value;
      if (rendered.has("recommend")) loadRecommendations(behavior.value);
      location.hash = "recommend";
      window.scrollTo(0, 0);
    });
  }
  for (const row of metrics.user_behavior) behavior.add(new Option(row.userId, row.userId));
  function showBehavior() {
    const row = metrics.user_behavior.find((user) => user.userId === Number(behavior.value));
    if (!row) return;
    const group = assignments.get(row.userId);
    byId("behavior-group").textContent = group == null ? "此批次暂无该用户的分群信息。"
      : "所属群体 " + group + " · 可在下方群体对比中查看该组的整体评分特征。";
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
  const allMovies = metrics.correlations.movie_tags_all;
  const screenedMovies = metrics.correlations.movie_tags_at_least_20;
  const untaggedMovies = allMovies.points.filter((row) => row.tag_count === 0).length;
  function showCorrelation() {
    const group = metrics.correlations[selector.value];
    const xLabel = selector.value === "user_activity" ? "评分次数" : "标签数";
    byId("correlation-summary").textContent = "样本量 " + group.sample_size.toLocaleString()
      + " · Spearman " + number(group.spearman, 3) + " · Pearson " + number(group.pearson, 3)
      + "。相关系数描述关联程度。";
    const interpretation = byId("correlation-interpretation");
    if (interpretation) {
      interpretation.hidden = selector.value === "user_activity";
      interpretation.textContent = "全样本中有 " + untaggedMovies.toLocaleString()
        + " 部电影没有标签，Spearman 为 " + number(allMovies.spearman, 3)
        + "。至少 20 条评分的电影有 " + screenedMovies.sample_size.toLocaleString()
        + " 部，Spearman 为 " + number(screenedMovies.spearman, 3)
        + "。筛选改变了样本构成，两个系数描述的是各自样本中的关联。";
    }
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
  const selected = cluster.comparison.find((row) => row.k === cluster.selected_k);
  byId("cluster-note").textContent = "选定 K = " + cluster.selected_k
    + " · 平均轮廓系数 " + number(selected?.mean_silhouette, 3)
    + " · 最终轮廓系数 " + number(cluster.silhouette, 3) + " · " + cluster.sample_size + " 名用户。"
    + "每个 K 用两个随机种子复跑，优先比较两次均达到最小群体人数的方案。"
    + "平均轮廓系数与最高值相差不超过 0.02 时，选较小的 K。";
  const groupLabels = cluster.groups.map((row) => "群体 " + row.group);
  horizontalBars("cluster-chart", groupLabels, cluster.groups.map((row) => row.users));
  draw("silhouette-chart", {
    legend: {data: ["平均轮廓系数", "种子 42", "种子 43"]},
    grid: {left: 50, right: 24, top: 42, bottom: 35},
    xAxis: {type: "category", data: cluster.comparison.map((row) => "K=" + row.k)},
    yAxis: {type: "value", min: 0, max: 1},
    series: [{type: "line", name: "平均轮廓系数", data: cluster.comparison.map((row) => row.mean_silhouette)},
      ...[42, 43].map((seed) => ({type: "line", name: "种子 " + seed,
        data: cluster.experiments.filter((row) => row.seed === seed).map((row) => row.silhouette)}))],
  });
  const mostActive = cluster.groups.at(-1);
  const clusterInterpretation = byId("cluster-interpretation");
  if (mostActive && clusterInterpretation) {
    clusterInterpretation.textContent = "群体 " + mostActive.group + " 平均评分次数最多，为 "
      + number(mostActive.average_count, 1) + " 次。"
      + "平均分反映打分高低，评分方差反映同一用户给分的波动。";
  }
  for (const [id, field, digits] of [
    ["cluster-count-chart", "average_count", 1],
    ["cluster-rating-chart", "average_rating", 2],
    ["cluster-variance-chart", "average_variance", 3],
  ]) {
    if (!byId(id)) continue;
    horizontalBars(id, groupLabels, cluster.groups.map((row) => Number(number(row[field], digits))),
      ([point]) => point.name + " · " + number(point.value, digits));
  }
  showTable("cluster-table", ["群体", "用户数", "平均评分次数", "平均评分", "平均评分方差"],
    cluster.groups.map((row) => ["群体 " + row.group, row.users, number(row.average_count, 1),
      number(row.average_rating, 2), number(row.average_variance, 3)]));
}

async function loadRecommendations(userId) {
  // 用户连续提交时，仅允许最后一次请求更新推荐表和提示。
  const request = ++recommendRequest;
  const status = byId("recommend-status");
  byId("recommend-table").replaceChildren();
  userId = userId.trim().replace(/^0+/, "");
  if (!/^[1-9][0-9]{0,9}$/.test(userId)) {
    status.textContent = "请输入有效的正整数用户编号。";
    return;
  }
  status.textContent = "正在读取推荐…";
  try {
    const result = await api("/api/recommendations/" + userId);
    if (request !== recommendRequest) return;
    status.textContent = "用户 " + result.user_id + " 的 " + result.movies.length + " 条推荐";
    const genreLabels = new Map(metrics.genres.map((row) => [row.genre, row.label]));
    // 名次按收缩后的分数排定，表格也显示同一个分数；旧批次没有 score 字段时退回原始预测分。
    showTable("recommend-table", ["名次", "电影", "类型", "历史评分数", "排序分"], result.movies.map((row) => [
      row.rank, movieName(row), row.genres?.split("|").map((genre) => genreLabels.get(genre) || genre).join("、"),
      row.rating_count, number(row.score ?? row.prediction, 3),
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
  // 候选门槛随批次走：早期批次的展示候选没有门槛，提示文字保持原样。
  if (experiment.display_min_rating_count) {
    byId("recommend-hint").textContent = "表中排序分为 ALS 预测分按评分次数收缩后的结果，因此可以超过 5。"
      + "历史评分数表示该电影在数据集中收到的评分条数；候选只包含评分次数不少于 "
      + experiment.display_min_rating_count + " 的电影，收缩强度 m=" + experiment.confidence_m + "。";
  }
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
  const ranking = experiment.ranking;
  const rankingNote = byId("als-ranking-note");
  if (!ranking) {
    rankingNote.textContent = "此批次未计算 Top 5 排序指标。";
    return;
  }
  rankingNote.textContent = "纳入 " + ranking.users + " 名测试集至少有一部 "
    + ranking.relevance_threshold + " 分及以上电影的用户。各方法只使用训练与验证数据生成候选，"
    + "使用同一组测试高分电影计算召回率和考虑命中位置的 NDCG。";
  const labels = {popularity: "热门电影", als: "ALS", als_min_ratings: "ALS（至少 " + ranking.low_support_threshold + " 条评分）",
    als_confidence: "ALS（置信度收缩，m=" + (ranking.confidence_m ?? "—") + "）"};
  showTable("als-ranking", ["方法", "Recall@5", "NDCG@5", "候选可覆盖的高分电影", "低样本推荐占比"],
    ranking.methods.map((row) => [labels[row.method], percent(row.recall), number(row.ndcg, 4),
      row.eligible_targets + " / " + ranking.targets, percent(row.recommended ? row.low_support / row.recommended : 0)]));
}

function updateCatalogPagination(result) {
  const page = result?.page ?? 1;
  // API 对空结果仍返回 1 页供页码计算，界面显示 0 页并停用导航。
  const pages = result?.total ? result.pages : 0;
  byId("catalog-prev").disabled = page <= 1;
  byId("catalog-next").disabled = page >= pages;

  const input = byId("catalog-page");
  if (!byId("catalog-page-size")) return;
  byId("catalog-total").textContent = "共 " + (result?.total.toLocaleString() ?? "—") + " 项";
  byId("catalog-page-info").textContent = pages ? page : "—";
  byId("catalog-pages").textContent = result ? pages : "—";
  input.max = pages || 1;
  input.value = "";
  input.disabled = pages <= 1;
}

async function loadCatalog() {
  // 搜索词变化和翻页共用请求序号，较早的响应不能覆盖新的目录结果。
  const request = ++catalogRequest;
  byId("catalog-status").textContent = "正在读取电影目录…";
  updateCatalogPagination();
  try {
    const result = await api("/api/catalog", {
      q: catalogQuery, page: catalogPage, page_size: byId("catalog-page-size")?.value ?? 20,
    });
    if (request !== catalogRequest) return;
    catalogPage = result.page;
    byId("catalog-status").textContent = result.total ? "共 " + result.total.toLocaleString()
      + " 部 · 第 " + result.page + " / " + result.pages + " 页" : "没有找到匹配的电影。";
    updateCatalogPagination(result);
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
  byId("catalog-page-size")?.addEventListener("change", () => {
    catalogPage = 1;
    loadCatalog();
  });
  byId("catalog-jump")?.addEventListener("submit", (event) => {
    event.preventDefault();
    catalogPage = byId("catalog-page").valueAsNumber;
    loadCatalog();
  });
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
  // ECharts 需要可见容器才能取得尺寸。首次打开时初始化，再次进入时按容器重新调整。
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

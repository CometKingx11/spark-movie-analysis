const dashboard = document.querySelector("#dashboard");
// 导航切换及后续查询始终使用首页指定的批次，避免跨批次混读图表和推荐。
const run = dashboard.dataset.run;
const byId = (id) => document.getElementById(id);
const number = (value, digits = 0) => value == null ? "—" : Number(value).toFixed(digits);
const percent = (value) => value == null ? "—" : (value * 100).toFixed(2) + "%";
const title = (movie) => movie.title_zh || movie.title;
const esc = (value) => String(value).replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
const rendered = new Set();
const charts = new Map();
// 每张图最近一次传入的配置（含 $token 占位），供主题切换时重绘。
const specs = new Map();
let metrics;
let catalogPage = 1;
let catalogQuery = "";
let catalogGenre = "";
let catalogRequest = 0;
let recommendRequest = 0;
let drawerRequest = 0;
let drawerTrigger = null;

// 图表配色不写死：配置里用 $token 占位，绘制时按当前主题求值。
// 这样切换深浅色只需用同一份配置重绘，不用重跑渲染函数、也不会重复绑定事件。
const THEMES = {
  light: {
    palette: ["#0f766e", "#0ea5e9", "#d97706", "#6366f1", "#10b981"],
    text: "#334155",
    muted: "#64748b",
    axisLine: "#e2e8f0",
    split: "#eef2f1",
    surface: "#ffffff",
    tooltipBg: "rgba(255,255,255,0.97)",
    tooltipBorder: "#e2e8f0",
    tooltipText: "#334155",
    tooltipShadow: "0 8px 24px rgba(15,23,42,.10)",
    areaTop: "rgba(15,118,110,0.22)",
    areaBottom: "rgba(15,118,110,0.02)",
    heat: ["#f0f7f5", "#a7d3cb", "#4f9c92", "#0f766e"],
    heatBorder: "rgba(255,255,255,.6)",
  },
  dark: {
    palette: ["#14b8a6", "#38bdf8", "#f59e0b", "#818cf8", "#34d399"],
    text: "#cbd5e1",
    muted: "#94a3b8",
    axisLine: "#334155",
    split: "#1f2937",
    surface: "#111827",
    tooltipBg: "rgba(17,24,39,0.97)",
    tooltipBorder: "#1f2937",
    tooltipText: "#e2e8f0",
    tooltipShadow: "0 8px 24px rgba(0,0,0,.55)",
    areaTop: "rgba(20,184,166,0.3)",
    areaBottom: "rgba(20,184,166,0.02)",
    heat: ["#111827", "#0f3b38", "#0e6f66", "#2dd4bf"],
    heatBorder: "rgba(15,23,42,.75)",
  },
};

const TOKENS = {
  "$text": (theme) => theme.text,
  "$muted": (theme) => theme.muted,
  "$axisLine": (theme) => theme.axisLine,
  "$split": (theme) => theme.split,
  "$surface": (theme) => theme.surface,
  "$c1": (theme) => theme.palette[0],
  "$c2": (theme) => theme.palette[1],
  "$c3": (theme) => theme.palette[2],
  "$c4": (theme) => theme.palette[3],
  "$heat": (theme) => theme.heat.slice(),
  "$heatBorder": (theme) => theme.heatBorder,
  "$area": (theme) => new echarts.graphic.LinearGradient(0, 0, 0, 1, [
    { offset: 0, color: theme.areaTop },
    { offset: 1, color: theme.areaBottom },
  ]),
};

function currentTheme() {
  return document.documentElement.dataset.theme === "dark" ? THEMES.dark : THEMES.light;
}

// 只遍历普通对象与数组；函数、日期、ECharts 渐变实例原样返回。
function resolveTokens(value, theme) {
  if (typeof value === "string") {
    const token = TOKENS[value];
    return token ? token(theme) : value;
  }
  if (Array.isArray(value)) return value.map((item) => resolveTokens(item, theme));
  if (value && Object.getPrototypeOf(value) === Object.prototype) {
    const output = {};
    for (const key of Object.keys(value)) output[key] = resolveTokens(value[key], theme);
    return output;
  }
  return value;
}

const AXIS_LABEL = { color: "$muted", fontSize: 11 };
const AXIS_LINE = { lineStyle: { color: "$axisLine" } };
const SPLIT_LINE = { lineStyle: { color: "$split", type: "dashed" } };

function node(tag, className = "", text = "") {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== "") element.textContent = text;
  return element;
}

function rankBadge(rank) {
  const badge = node("span", "rank-badge", String(rank));
  if (rank <= 3) badge.dataset.rank = String(rank);
  return badge;
}

function scoreNode(value, digits = 2, high = false) {
  const score = node("span", "score", number(value, digits));
  if (high) score.dataset.high = "1";
  return score;
}

function genrePills(genres, labels) {
  const wrap = node("div", "pill-row");
  for (const genre of (genres || "").split("|").filter(Boolean)) {
    // 点击类型胶囊跳到电影目录并按该类型筛选，由文档级委托统一处理。
    const pill = node("button", "pill pill-btn", labels.get(genre) || genre);
    pill.type = "button";
    pill.dataset.genre = genre;
    pill.title = "在电影目录中查看该类型";
    wrap.append(pill);
  }
  return wrap;
}

function metricItem(label, value) {
  const item = node("span", "metric", label);
  item.append(node("strong", "", value));
  return item;
}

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
  // 原样保留带令牌的配置，切主题时用它重绘。
  specs.set(id, options);
  const theme = currentTheme();
  const base = {
    color: theme.palette,
    animation: false,
    textStyle: { color: theme.text, fontFamily: '"Microsoft YaHei", system-ui, sans-serif' },
    grid: { left: 12, right: 20, top: 24, bottom: 12, containLabel: true },
    tooltip: {
      trigger: "axis",
      backgroundColor: theme.tooltipBg,
      borderColor: theme.tooltipBorder,
      borderWidth: 1,
      padding: [10, 12],
      textStyle: { color: theme.tooltipText, fontSize: 12, lineHeight: 18 },
      extraCssText: "box-shadow: " + theme.tooltipShadow + "; border-radius: 10px;",
    },
  };
  const spec = resolveTokens(options, theme);
  // tooltip 单独合并，避免各图表只传 formatter 时丢掉统一的浮层样式。
  charts.get(id).setOption({
    ...base,
    ...spec,
    tooltip: {...base.tooltip, ...(spec.tooltip || {})},
  }, {notMerge: true});
}

function categoryAxis(data, extra = {}) {
  return { type: "category", data, axisLine: AXIS_LINE, axisTick: { show: false }, axisLabel: AXIS_LABEL, ...extra };
}

function valueAxis(extra = {}) {
  return { type: "value", axisLine: { show: false }, axisTick: { show: false }, axisLabel: AXIS_LABEL, splitLine: SPLIT_LINE, ...extra };
}

function showTable(id, columns, rows, decorate) {
  const table = document.createElement("table");
  const headers = table.createTHead().insertRow();
  for (const label of columns) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    headers.append(cell);
  }
  const body = table.createTBody();
  rows.forEach((values, index) => {
    const row = body.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    }
    if (decorate) decorate(row, values, index);
  });
  byId(id).replaceChildren(table);
}

function markCurrent(row, label = "当前采用") {
  row.dataset.current = "1";
  row.cells[0].append(node("span", "badge badge-active", label));
}

function movieName(movie) {
  // 片名是详情抽屉的入口；用按钮而不是 a，避免改动现有 hash 路由。
  const name = node("button", "movie-link");
  name.type = "button";
  if (movie.movieId != null) name.dataset.movieId = String(movie.movieId);
  name.title = "查看电影详情";
  name.append(document.createTextNode(title(movie)));
  if (movie.title_zh && movie.title !== movie.title_zh) {
    name.append(node("small", "original-title", movie.title));
  }
  return name;
}

function horizontalBars(id, labels, values, formatter, extra = {}) {
  draw(id, {
    grid: { left: 8, right: 52, top: 8, bottom: 12, containLabel: true },
    xAxis: valueAxis(),
    yAxis: categoryAxis(labels, {
      inverse: true,
      axisLabel: { ...AXIS_LABEL, width: window.innerWidth < 650 ? 96 : 190, overflow: "truncate" },
    }),
    tooltip: { formatter },
    series: [{
      type: "bar",
      data: values,
      barMaxWidth: 16,
      itemStyle: { borderRadius: [0, 4, 4, 0], color: "$c1" },
      label: { show: true, position: "right", color: "$text", fontSize: 11 },
      ...extra,
    }],
  });
}

function lineChart(id, labels, values, name, formatter) {
  draw(id, {
    grid: { left: 12, right: 22, top: 24, bottom: 12, containLabel: true },
    xAxis: categoryAxis(labels, { axisLabel: { ...AXIS_LABEL, hideOverlap: true } }),
    yAxis: valueAxis({ minInterval: 1 }),
    tooltip: { formatter },
    series: [{
      type: "line", name, data: values, showSymbol: false, smooth: true,
      lineStyle: { width: 2, color: "$c1" },
      areaStyle: { opacity: 1, color: "$area" },
    }],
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
    return `<strong>${esc(title(row))}</strong><br>评分次数 ${row.rating_count} · 平均评分 ${number(row.average_rating, 2)}`;
  });
  showTable(tableId, ["名次", "电影", "评分次数", "平均评分"],
    movies.map((row, index) => [
      rankBadge(index + 1),
      movieName(row),
      row.rating_count,
      scoreNode(row.average_rating, 2, metric !== "rating_count" && row.average_rating >= 4),
    ]));
}

// 热力图的一句话结论：最集中的单格、全天高峰小时、周末占比。
function heatSummary() {
  const rows = metrics.rating_time.heatmap;
  if (!rows.length) return "";
  const dayNames = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  let peakCell = rows[0];
  const byHour = new Array(24).fill(0);
  const byDay = new Array(7).fill(0);
  for (const row of rows) {
    if (row.count > peakCell.count) peakCell = row;
    byHour[row.hour] += row.count;
    byDay[row.weekday] += row.count;
  }
  const total = byDay.reduce((sum, value) => sum + value, 0) || 1;
  const peakHour = byHour.indexOf(Math.max(...byHour));
  const two = (value) => String(value).padStart(2, "0");
  return "评分最集中的单格是 " + dayNames[peakCell.weekday] + " " + two(peakCell.hour) + ":00（"
    + peakCell.count.toLocaleString() + " 条）；按小时看 " + two(peakHour) + " 时累计最多，占 "
    + (byHour[peakHour] / total * 100).toFixed(1) + "%；周末两天合计占 "
    + ((byDay[5] + byDay[6]) / total * 100).toFixed(1) + "%。";
}

// 相关系数的大白话解释：只说趋势方向和强弱，并明确不构成因果。
function correlationSummary(sample, xLabel, rho) {
  const absolute = Math.abs(rho);
  let trend;
  if (absolute < 0.15) trend = "几乎不变";
  else if (absolute < 0.3) trend = rho > 0 ? "略微升高" : "略微降低";
  else if (absolute < 0.5) trend = rho > 0 ? "明显升高" : "明显降低";
  else trend = rho > 0 ? "大幅升高" : "大幅降低";
  return "在 " + sample + "中，" + xLabel + "越多，平均评分" + trend
    + "（Spearman " + number(rho, 3) + "）；相关系数只说明同向或反向的变化趋势，不代表因果。";
}

function renderFilms() {
  ranking("high-chart", "high-table", metrics.high_rated, "average_rating");
  horizontalBars("genre-chart", metrics.genres.map((row) => row.label), metrics.genres.map((row) => row.movie_count),
    ([point]) => {
      const row = metrics.genres[point.dataIndex];
      return `<strong>${esc(row.label)}</strong><br>电影 ${row.movie_count} 部 · 评分 ${row.rating_count.toLocaleString()} 次<br>平均评分 ${number(row.average_rating, 2)}`;
    });
  const distribution = metrics.rating_distribution;
  draw("distribution-chart", {
    grid: { left: 12, right: 20, top: 24, bottom: 12, containLabel: true },
    xAxis: categoryAxis(distribution.map((row) => number(row.rating, 1))),
    yAxis: valueAxis({ minInterval: 1 }),
    tooltip: {
      formatter: ([point]) => {
        const row = distribution[point.dataIndex];
        return `<strong>${number(row.rating, 1)} 分</strong><br>${row.count.toLocaleString()} 条 · ${percent(row.count / metrics.overview.ratings)}`;
      },
    },
    series: [{
      type: "bar",
      data: distribution.map((row) => row.count),
      barMaxWidth: 34,
      itemStyle: { borderRadius: [4, 4, 0, 0], color: "$c1" },
    }],
  });
  byId("year-note").textContent = "无法识别上映年份的 " + metrics.overview.unknown_year + " 部电影单独计数。";
  lineChart("year-chart", metrics.years.map((row) => row.year), metrics.years.map((row) => row.movie_count), "电影数量",
    ([point]) => {
      const row = metrics.years[point.dataIndex];
      return `<strong>${row.year} 年</strong><br>电影 ${row.movie_count} 部 · 评分 ${row.rating_count.toLocaleString()} 次<br>平均评分 ${number(row.average_rating, 2)}`;
    });

  const weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  const hours = Array.from({length: 24}, (_, index) => String(index).padStart(2, "0"));
  const counts = new Map(metrics.rating_time.heatmap.map((row) => [row.weekday + ":" + row.hour, row.count]));
  const cells = weekdays.flatMap((_, day) => hours.map((_, hour) => [hour, day, counts.get(day + ":" + hour) || 0]));
  draw("heat-chart", {
    grid: { left: 46, right: 20, top: 10, bottom: 58, containLabel: true },
    tooltip: {
      trigger: "item",
      formatter: ({data}) => `<strong>${weekdays[data[1]]} ${hours[data[0]]}:00 UTC</strong><br>${data[2].toLocaleString()} 条评分`,
    },
    xAxis: categoryAxis(hours, { splitArea: { show: false } }),
    yAxis: categoryAxis(weekdays, { inverse: true, splitArea: { show: false } }),
    visualMap: {
      min: 0, max: Math.max(...cells.map((cell) => cell[2])),
      orient: "horizontal", left: "center", bottom: 0, itemWidth: 10, itemHeight: 90,
      textStyle: { color: "$muted", fontSize: 10 },
      inRange: { color: "$heat" },
    },
    series: [{type: "heatmap", data: cells, itemStyle: { borderColor: "$heatBorder", borderWidth: 1 }}],
  });
  byId("heat-conclusion").textContent = heatSummary();
  const monthly = monthlySeries(metrics.rating_time.monthly);
  lineChart("month-chart", monthly.map((row) => row.month), monthly.map((row) => row.count), "每月评分次数",
    ([point]) => `<strong>${point.name}</strong><br>${point.value.toLocaleString()} 条评分`);
  if (byId("tags-chart")) {
    const topTags = metrics.tags.slice(0, 10);
    horizontalBars("tags-chart", topTags.map((row) => row.tag), topTags.map((row) => row.count),
      ([point]) => `${esc(point.name)} · ${point.value} 次`);
  }
  showTable("tags-table", ["名次", "标签", "出现次数"],
    metrics.tags.map((row, index) => [index + 1, row.tag, row.count]));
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
    const badge = byId("behavior-group");
    badge.textContent = group == null ? "暂无分群信息" : "所属群体 " + group;
    badge.classList.toggle("badge-muted", group == null);
    const stats = [
      ["评分次数", row.rating_count.toLocaleString()],
      ["平均评分", number(row.average_rating, 2)],
      ["最高评分", row.max_rating],
      ["最低评分", row.min_rating],
      ["评分方差", number(row.variance, 3)],
    ];
    byId("behavior-stats").replaceChildren(...stats.map(([label, value]) => {
      const box = node("div", "stat");
      box.append(node("span", "", label), node("strong", "", String(value)));
      return box;
    }));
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
    byId("correlation-summary").replaceChildren(
      metricItem("样本量", group.sample_size.toLocaleString()),
      metricItem("Spearman", number(group.spearman, 3)),
      metricItem("Pearson", number(group.pearson, 3)),
    );
    const interpretation = byId("correlation-interpretation");
    if (interpretation) {
      interpretation.hidden = selector.value === "user_activity";
      interpretation.textContent = "全样本中有 " + untaggedMovies.toLocaleString()
        + " 部电影没有标签，Spearman 为 " + number(allMovies.spearman, 3)
        + "。至少 20 条评分的电影有 " + screenedMovies.sample_size.toLocaleString()
        + " 部，Spearman 为 " + number(screenedMovies.spearman, 3)
        + "。筛选改变了样本构成，两个系数描述的是各自样本中的关联。";
    }
    const sample = group.sample_size.toLocaleString()
      + (selector.value === "user_activity" ? " 名用户" : " 部电影");
    byId("correlation-conclusion").textContent = correlationSummary(sample, xLabel, group.spearman);
    draw("correlation-chart", {
      grid: { left: 12, right: 24, top: 30, bottom: 26, containLabel: true },
      xAxis: valueAxis({ name: xLabel, nameLocation: "middle", nameGap: 20, nameTextStyle: { color: "$muted", fontSize: 11 } }),
      yAxis: valueAxis({ min: 0.5, max: 5, name: "平均评分", nameTextStyle: { color: "$muted", fontSize: 11 } }),
      tooltip: {
        trigger: "item",
        formatter: ({data}) => `编号 ${data[2]}<br>${xLabel} ${data[0]} · 平均评分 ${number(data[1], 2)}`,
      },
      series: [{
        type: "scatter",
        symbolSize: group.sample_size > 1000 ? 5 : 7,
        itemStyle: { color: "$c1", opacity: 0.35 },
        emphasis: { itemStyle: { opacity: 0.9 } },
        data: group.points.map((row) => [row[group.x], row[group.y], row.userId ?? row.movieId]),
      }],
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
  horizontalBars("cluster-chart", groupLabels, cluster.groups.map((row) => row.users),
    ([point]) => `${esc(point.name)} · ${point.value} 人`);
  const highlight = (k) => k === cluster.selected_k;
  draw("silhouette-chart", {
    grid: { left: 12, right: 24, top: 38, bottom: 12, containLabel: true },
    legend: { data: ["平均轮廓系数", "种子 42", "种子 43"], top: 0, itemWidth: 10, itemHeight: 8,
      textStyle: { color: "$muted", fontSize: 11 } },
    xAxis: categoryAxis(cluster.comparison.map((row) => "K=" + row.k)),
    yAxis: valueAxis({ min: 0, max: 1 }),
    tooltip: { trigger: "axis" },
    series: [
      {
        type: "line", name: "平均轮廓系数", smooth: true, symbolSize: 7,
        lineStyle: { width: 2.5, color: "$c1" },
        itemStyle: { color: "$c1" },
        data: cluster.comparison.map((row) => ({
          value: row.mean_silhouette,
          symbolSize: highlight(row.k) ? 11 : 7,
          itemStyle: highlight(row.k) ? { color: "$c3", borderColor: "$surface", borderWidth: 2 } : undefined,
          label: highlight(row.k) ? { show: true, position: "top", color: "$c3", fontSize: 11,
            formatter: "K=" + row.k + " 选中" } : undefined,
        })),
      },
      ...[42, 43].map((seed, index) => ({
        type: "line", name: "种子 " + seed, smooth: true, symbolSize: 4,
        lineStyle: { width: 1.5, type: "dashed", color: ["$c2", "$c4"][index] },
        itemStyle: { color: ["$c2", "$c4"][index] },
        data: cluster.experiments.filter((row) => row.seed === seed).map((row) => row.silhouette),
      })),
    ],
  });
  const clusterInterpretation = byId("cluster-interpretation");
  if (clusterInterpretation) {
    clusterInterpretation.textContent = "平均分反映打分高低，评分方差反映同一用户给分的波动，两者都按群体取平均。";
  }
  const clusterConclusion = byId("cluster-conclusion");
  if (clusterConclusion && cluster.groups.length) {
    const busiest = cluster.groups.reduce((a, b) => (b.average_count > a.average_count ? b : a));
    const quietest = cluster.groups.reduce((a, b) => (b.average_count < a.average_count ? b : a));
    const smallest = cluster.groups.reduce((a, b) => (b.users < a.users ? b : a));
    const busiestText = busiest.group === smallest.group
      ? "群体 " + busiest.group + " 只有 " + busiest.users + " 人，却是评分最活跃的群体，人均 "
        + number(busiest.average_count, 1) + " 次"
      : "群体 " + busiest.group + " 是评分最活跃的群体，人均 " + number(busiest.average_count, 1)
        + " 次（" + busiest.users + " 人，占 " + (busiest.users / cluster.sample_size * 100).toFixed(1) + "%）";
    clusterConclusion.textContent = busiestText + "；最不活跃的群体 " + quietest.group + " 人均只有 "
      + number(quietest.average_count, 1) + " 次。";
  }
  for (const [id, field, digits, color] of [
    ["cluster-count-chart", "average_count", 1, "$c1"],
    ["cluster-rating-chart", "average_rating", 2, "$c2"],
    ["cluster-variance-chart", "average_variance", 3, "$c3"],
  ]) {
    if (!byId(id)) continue;
    horizontalBars(id, groupLabels, cluster.groups.map((row) => Number(number(row[field], digits))),
      ([point]) => `${esc(point.name)} · ${number(point.value, digits)}`,
      { itemStyle: { borderRadius: [0, 4, 4, 0], color } });
  }
  showTable("cluster-table", ["群体", "用户数", "平均评分次数", "平均评分", "平均评分方差"],
    cluster.groups.map((row) => ["群体 " + row.group, row.users, number(row.average_count, 1),
      number(row.average_rating, 2), number(row.average_variance, 3)]));
}

// 历史偏好对照：把「他常看什么、给什么打过高分」放在推荐结果正上方。
function renderPreference(profile, labels) {
  const panel = byId("preference-panel");
  if (!panel) return;
  if (!profile) {
    panel.hidden = true;
    panel.replaceChildren();
    return;
  }
  const head = node("div", "pref-head");
  head.append(node("span", "pref-title", "历史偏好参考"));
  head.append(node("span", "hint", "该用户共 " + profile.rating_count.toLocaleString()
    + " 条评分，平均 " + number(profile.average_rating, 2) + " 分；以下类型与电影均来自他自己的评分记录。"));

  const grid = node("div", "pref-grid");

  const genreBlock = node("div", "pref-block");
  genreBlock.append(node("span", "pref-label", "最常看的类型"));
  if (profile.genres.length) {
    const pills = node("div", "pill-row");
    for (const row of profile.genres.slice(0, 3)) {
      const pill = node("button", "pill pill-btn", (labels.get(row.genre) || row.genre) + " · " + row.count);
      pill.type = "button";
      pill.dataset.genre = row.genre;
      pill.title = "在电影目录中查看该类型";
      pills.append(pill);
    }
    genreBlock.append(pills);
  } else {
    genreBlock.append(node("p", "hint", "暂无类型记录。"));
  }

  const movieBlock = node("div", "pref-block");
  movieBlock.append(node("span", "pref-label", "打过最高分的电影"));
  if (profile.movies.length) {
    const list = node("div", "pref-movies");
    for (const row of profile.movies) {
      const item = node("button", "pref-movie");
      item.type = "button";
      item.dataset.movieId = String(row.movieId);
      item.title = "查看电影详情";
      item.append(document.createTextNode(row.title_zh || row.title));
      item.append(node("strong", "", number(row.rating, 1)));
      list.append(item);
    }
    movieBlock.append(list);
  } else {
    movieBlock.append(node("p", "hint", "暂无评分记录。"));
  }

  grid.append(genreBlock, movieBlock);
  panel.replaceChildren(head, grid);
  panel.hidden = false;
}

// 推荐理由：把这部电影的类型与该用户的历史评分对上，说明它为什么值得排在前面。
// 用户在某类型上不足 5 条评分时不算数，避免「2 部片打 5 分」这种没有说服力的依据。
function recommendationReason(movie, profile, labels) {
  if (!profile || !profile.genre_stats) return null;
  const stats = profile.genre_stats;
  const matched = (movie.genres || "").split("|").filter(Boolean)
    .map((genre) => [genre, stats[genre]])
    .filter(([, item]) => item && item.count >= 5)
    .sort((a, b) => b[1].count - a[1].count);
  const line = node("p", "rec-reason");
  if (matched.length) {
    const [genre, item] = matched[0];
    line.append(node("span", "rec-reason-tag", "偏好"));
    line.append(node("span", "", "你给「" + (labels.get(genre) || genre) + "」类电影平均打 "
      + number(item.average_rating, 2) + " 分（" + item.count + " 部）"));
    return line;
  }
  line.append(node("span", "rec-reason-tag", "参考"));
  line.append(node("span", "", "类型与你的历史偏好重合较少，主要按 ALS 预测分排序"));
  return line;
}

function renderRecommendationCards(movies, labels, profile) {
  const wrap = byId("recommend-cards");
  wrap.replaceChildren(...movies.map((row) => {
    const card = node("article", "rec-card");
    const top = node("div", "rec-top");
    top.append(rankBadge(row.rank));
    const scoreWrap = node("div", "rec-score");
    scoreWrap.append(node("span", "rec-score-label", "排序分"));
    scoreWrap.append(scoreNode(row.score ?? row.prediction, 3, true));
    top.append(scoreWrap);
    card.append(top);

    const heading = node("div", "rec-title", title(row));
    if (row.title_zh && row.title !== row.title_zh) heading.append(node("small", "", row.title));
    card.append(heading);
    card.append(genrePills(row.genres, labels));

    const reason = recommendationReason(row, profile, labels);
    if (reason) card.append(reason);

    const foot = node("div", "rec-foot");
    foot.append(node("span", "", "历史评分数"));
    foot.append(node("strong", "", String(row.rating_count ?? "—")));
    card.append(foot);
    return card;
  }));
}

async function loadRecommendations(userId) {
  // 用户连续提交时，仅允许最后一次请求更新推荐卡片和提示。
  const request = ++recommendRequest;
  const status = byId("recommend-status");
  byId("recommend-cards").replaceChildren();
  userId = userId.trim().replace(/^0+/, "");
  if (!/^[1-9][0-9]{0,9}$/.test(userId)) {
    status.textContent = "请输入有效的正整数用户编号。";
    renderPreference(null, new Map());
    return;
  }
  status.textContent = "正在读取推荐…";
  try {
    // 偏好对照是附加信息：接口失败时只隐藏这一栏，不影响推荐结果本身。
    const [result, profile] = await Promise.all([
      api("/api/recommendations/" + userId),
      api("/api/users/" + userId + "/preferences").catch(() => null),
    ]);
    if (request !== recommendRequest) return;
    status.textContent = "用户 " + result.user_id + " 的 " + result.movies.length + " 条推荐";
    const genreLabels = new Map(metrics.genres.map((row) => [row.genre, row.label]));
    renderRecommendationCards(result.movies, genreLabels, profile);
    renderPreference(profile, genreLabels);
  } catch (error) {
    if (request === recommendRequest) {
      byId("recommend-status").textContent = error.message;
      renderPreference(null, new Map());
    }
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
  for (const button of document.querySelectorAll("[data-quick-user]")) {
    button.addEventListener("click", () => {
      byId("recommend-user").value = button.dataset.quickUser;
      loadRecommendations(button.dataset.quickUser);
    });
  }
  loadRecommendations(byId("recommend-user").value);

  const experiment = metrics.als;
  // 候选门槛随批次走：早期批次的展示候选没有门槛，提示文字保持原样。
  if (experiment.display_min_rating_count) {
    byId("recommend-hint").textContent = "卡片中排序分为 ALS 预测分按评分次数收缩后的结果，因此可以超过 5。"
      + "历史评分数表示该电影在数据集中收到的评分条数；候选只包含评分次数不少于 "
      + experiment.display_min_rating_count + " 的电影，收缩强度 m=" + experiment.confidence_m + "。";
  }
  byId("als-note").textContent = "选定 rank=" + experiment.selected_rank + "，regParam=" + experiment.selected_reg_param
    + "。测试集预测覆盖率 " + percent(experiment.test.coverage)
    + "。基线为训练集电影均分，两者在同一组可预测样本上比较。";

  showTable("als-test", ["测试方法", "RMSE", "MAE", "评价样本数"], [
    ["ALS", number(experiment.test.rmse, 4), number(experiment.test.mae, 4), experiment.test.predicted.toLocaleString()],
    ["电影均分基线", number(experiment.test.baseline_rmse, 4), number(experiment.test.baseline_mae, 4), experiment.test.predicted.toLocaleString()],
  ], (row, values, index) => { if (index === 0) markCurrent(row); });

  const bestIndex = experiment.validation.findIndex((row) => row.rank === experiment.selected_rank
    && Number(row.reg_param) === Number(experiment.selected_reg_param));
  showTable("als-validation", ["rank", "regParam", "RMSE", "MAE", "预测覆盖率", "训练耗时（秒）"],
    experiment.validation.map((row) => [row.rank, row.reg_param, number(row.rmse, 4), number(row.mae, 4),
      percent(row.coverage), number(row.train_seconds, 1)]),
    (row, values, index) => { if (index === bestIndex) markCurrent(row); });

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
  const currentMethod = ranking.methods.some((row) => row.method === "als_confidence") ? "als_confidence" : "als_min_ratings";
  showTable("als-ranking", ["方法", "Recall@5", "NDCG@5", "候选可覆盖的高分电影", "低样本推荐占比"],
    ranking.methods.map((row) => [labels[row.method] ?? row.method, percent(row.recall), number(row.ndcg, 4),
      row.eligible_targets.toLocaleString() + " / " + ranking.targets.toLocaleString(),
      percent(row.recommended ? row.low_support / row.recommended : 0)]),
    (row, values, index) => { if (ranking.methods[index].method === currentMethod) markCurrent(row); });
}

/* ---------- 电影详情抽屉 ---------- */

function disposeChart(id) {
  // 抽屉每次打开都重建内容，先释放上一份实例，避免图表挂在已移除的节点上。
  const chart = charts.get(id);
  if (chart) {
    chart.dispose();
    charts.delete(id);
  }
  specs.delete(id);
}

function closeDrawer() {
  const drawer = byId("movie-drawer");
  if (!drawer || !drawer.classList.contains("open")) return;
  drawer.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
  document.body.classList.remove("drawer-open");
  if (drawerTrigger && typeof drawerTrigger.focus === "function") drawerTrigger.focus();
  drawerTrigger = null;
}

async function openMovie(movieId) {
  const drawer = byId("movie-drawer");
  const body = byId("drawer-body");
  if (!drawer || !body) return;
  drawerTrigger = document.activeElement;
  drawer.classList.add("open");
  drawer.setAttribute("aria-hidden", "false");
  document.body.classList.add("drawer-open");
  byId("drawer-title").textContent = "电影详情";
  byId("drawer-subtitle").textContent = "编号 " + movieId;
  disposeChart("drawer-chart");
  body.replaceChildren(node("p", "hint", "正在读取电影详情…"));
  drawer.querySelector(".drawer-close").focus();

  const request = ++drawerRequest;
  try {
    const detail = await api("/api/movies/" + movieId);
    if (request !== drawerRequest) return;
    renderMovieDetail(detail);
  } catch (error) {
    if (request === drawerRequest) body.replaceChildren(node("p", "drawer-empty", error.message));
  }
}

function renderMovieDetail(detail) {
  const movie = detail.movie;
  const labels = new Map(metrics.genres.map((row) => [row.genre, row.label]));
  byId("drawer-title").textContent = title(movie);
  byId("drawer-subtitle").textContent = movie.title_zh && movie.title !== movie.title_zh ? movie.title : "";

  const meta = node("div", "drawer-meta");
  meta.append(node("span", "", movie.year ? movie.year + " 年" : "上映年份未知"));
  meta.append(node("span", "", "·"));
  meta.append(node("span", "", "评分 " + Number(movie.rating_count || 0).toLocaleString() + " 次"));
  meta.append(node("span", "", "·"));
  meta.append(node("span", "", "平均"));
  meta.append(scoreNode(movie.average_rating, 2, (movie.average_rating || 0) >= 4));

  const distribution = detail.distribution || [];
  const distributionSection = node("section", "drawer-section");
  distributionSection.append(node("h3", "", "评分分布"));
  if (distribution.length) {
    const box = node("div", "chart");
    box.id = "drawer-chart";
    box.style.height = "180px";
    distributionSection.append(box);
  } else {
    distributionSection.append(node("p", "drawer-empty", "暂无评分数据。"));
  }

  const tagSection = node("section", "drawer-section");
  tagSection.append(node("h3", "", "用户常见标签"));
  if (detail.tags && detail.tags.length) {
    const pills = node("div", "pill-row");
    for (const row of detail.tags) {
      pills.append(node("span", "pill", row.count > 1 ? row.tag + " × " + row.count : row.tag));
    }
    tagSection.append(pills);
  } else {
    tagSection.append(node("p", "drawer-empty", "暂无用户标签"));
  }

  byId("drawer-body").replaceChildren(meta, genrePills(movie.genres, labels), distributionSection, tagSection);
  if (distribution.length) {
    // 等一帧再画，确保抽屉已经完成布局、容器有宽度。
    requestAnimationFrame(() => drawDistribution(distribution));
  }
}

function drawDistribution(rows) {
  draw("drawer-chart", {
    grid: { left: 6, right: 12, top: 20, bottom: 4, containLabel: true },
    xAxis: categoryAxis(rows.map(([rating]) => number(rating, 1))),
    yAxis: valueAxis({ minInterval: 1 }),
    tooltip: {
      formatter: ([point]) => {
        const row = rows[point.dataIndex];
        return "<strong>" + number(row[0], 1) + " 分</strong><br>" + row[1].toLocaleString() + " 条评分";
      },
    },
    series: [{
      type: "bar",
      data: rows.map(([, count]) => count),
      barMaxWidth: 24,
      itemStyle: { borderRadius: [4, 4, 0, 0], color: "$c1" },
    }],
  });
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
      genre: catalogGenre,
    });
    if (request !== catalogRequest) return;
    catalogPage = result.page;
    const labels = new Map(metrics.genres.map((row) => [row.genre, row.label]));
    const genreName = catalogGenre ? labels.get(catalogGenre) || catalogGenre : "";
    byId("catalog-status").textContent = result.total
      ? (genreName ? "类型 " + genreName + " · " : "") + "共 " + result.total.toLocaleString()
        + " 部 · 第 " + result.page + " / " + result.pages + " 页"
      : "没有找到匹配的电影。";
    updateCatalogPagination(result);
    showTable("catalog-table", ["电影", "上映年份", "类型", "评分次数", "平均评分"],
      result.movies.map((row) => [
        movieName(row), row.year ?? "未知", genrePills(row.genres, labels),
        row.rating_count, scoreNode(row.average_rating, 2, row.average_rating >= 4),
      ]));
  } catch (error) {
    if (request === catalogRequest) {
      byId("catalog-table").replaceChildren();
      byId("catalog-status").textContent = error.message;
    }
  }
}

// 从任意位置点击类型胶囊：切到电影目录、按该类型筛选并回到第一页。
function selectGenre(genre) {
  closeDrawer();
  catalogGenre = genre || "";
  const select = byId("catalog-genre");
  if (select) select.value = catalogGenre;
  catalogPage = 1;
  if (rendered.has("catalog")) loadCatalog();
  if (location.hash !== "#catalog") location.hash = "catalog";
  window.scrollTo(0, 0);
}

function renderCatalog() {
  const genreSelect = byId("catalog-genre");
  if (genreSelect) {
    // 选项按电影数量从多到少排列，顺序直接沿用批次里的类型统计。
    genreSelect.replaceChildren(new Option("全部类型", ""));
    for (const row of metrics.genres) {
      genreSelect.add(new Option(row.label + "（" + row.movie_count.toLocaleString() + "）", row.genre));
    }
    genreSelect.value = catalogGenre;
    genreSelect.addEventListener("change", () => {
      catalogGenre = genreSelect.value;
      catalogPage = 1;
      loadCatalog();
    });
  }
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

function initTabs() {
  const tabs = [...document.querySelectorAll("[data-tab]")];
  const panels = [...document.querySelectorAll("[data-panel]")];
  if (!tabs.length) return;
  const select = (name) => {
    tabs.forEach((tab) => tab.setAttribute("aria-selected", String(tab.dataset.tab === name)));
    panels.forEach((panel) => { panel.hidden = panel.dataset.panel !== name; });
  };
  tabs.forEach((tab) => tab.addEventListener("click", () => select(tab.dataset.tab)));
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

// 深浅色切换：用保存的配置按新主题重绘，坐标轴、网格、图例与浮层一起更新。
function repaintCharts() {
  for (const [id, spec] of specs) {
    // 抽屉关闭后容器可能已被移除，跳过即可，下次打开会重建。
    if (byId(id)) draw(id, spec);
  }
  resizeCharts();
}

async function start() {
  try {
    metrics = (await api("/api/analysis")).metrics;
    if (!metrics.overview) throw new Error("此批次暂无分析结果。");
    byId("load-status").hidden = true;
    initTabs();
    document.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => {
      location.hash = button.dataset.page;
      window.scrollTo(0, 0);
    }));
    window.addEventListener("hashchange", () => showPage(location.hash.slice(1)));
    window.addEventListener("resize", resizeCharts);
    document.addEventListener("themechange", repaintCharts);
    // 卡片和表格都是动态生成的，用一次委托处理所有类型胶囊、片名与抽屉关闭。
    document.addEventListener("click", (event) => {
      const pill = event.target.closest("[data-genre]");
      if (pill) {
        selectGenre(pill.dataset.genre);
        return;
      }
      const name = event.target.closest("[data-movie-id]");
      if (name) {
        openMovie(name.dataset.movieId);
        return;
      }
      if (event.target.closest("[data-drawer-close]")) closeDrawer();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeDrawer();
    });
    showPage(location.hash.slice(1));
  } catch (error) {
    byId("load-status").hidden = false;
    byId("load-status").textContent = error.message;
  }
}

start();

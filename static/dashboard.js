const rows = JSON.parse(document.querySelector("#ranking-data").textContent);
const chart = echarts.init(document.querySelector("#ranking-chart"), null, {renderer: "svg"});
const compact = window.innerWidth < 650;

chart.setOption({
  grid: {left: 8, right: 35, top: 8, bottom: 26, containLabel: true},
  tooltip: {
    trigger: "axis",
    renderMode: "richText",
    formatter: ([point]) => {
      const movie = rows[point.dataIndex];
      const title = movie.title_zh ? movie.title_zh + "\n" + movie.title : movie.title;
      return title + "\n评分次数 " + movie.rating_count + "\n平均评分 " + movie.average_rating.toFixed(2);
    },
  },
  xAxis: {type: "value", minInterval: 1},
  yAxis: {
    type: "category",
    inverse: true,
    data: rows.map((movie) => movie.title_zh || movie.title),
    axisLabel: {width: compact ? 95 : 230, overflow: "truncate"},
  },
  series: [{
    type: "bar",
    data: rows.map((movie) => movie.rating_count),
    itemStyle: {color: "#237e73", borderRadius: [0, 4, 4, 0]},
    label: {show: true, position: "right"},
  }],
});
window.addEventListener("resize", () => chart.resize());

const rows = JSON.parse(document.querySelector("#ranking-data").textContent);
const chart = echarts.init(document.querySelector("#ranking-chart"), null, {renderer: "svg"});
const compact = window.innerWidth < 650;

// 旧版单榜页同样跟随深浅色：图表不读 CSS 变量，按主题重新设置一次。
function palette() {
  const dark = document.documentElement.dataset.theme === "dark";
  return {
    bar: dark ? "#14b8a6" : "#237e73",
    label: dark ? "#cbd5e1" : "#334155",
    axis: dark ? "#94a3b8" : "#64748b",
    axisLine: dark ? "#334155" : "#e2e8f0",
    split: dark ? "#1f2937" : "#eef2f1",
    tipBg: dark ? "rgba(17,24,39,0.97)" : "rgba(255,255,255,0.97)",
    tipBorder: dark ? "#1f2937" : "#e2e8f0",
    tipText: dark ? "#e2e8f0" : "#334155",
  };
}

function render() {
  const tone = palette();
  chart.setOption({
    grid: {left: 8, right: 35, top: 8, bottom: 26, containLabel: true},
    textStyle: {color: tone.label, fontFamily: '"Microsoft YaHei", system-ui, sans-serif'},
    tooltip: {
      trigger: "axis",
      renderMode: "richText",
      backgroundColor: tone.tipBg,
      borderColor: tone.tipBorder,
      textStyle: {color: tone.tipText, fontSize: 12},
      formatter: ([point]) => {
        const movie = rows[point.dataIndex];
        const title = movie.title_zh ? movie.title_zh + "\n" + movie.title : movie.title;
        return title + "\n评分次数 " + movie.rating_count + "\n平均评分 " + movie.average_rating.toFixed(2);
      },
    },
    xAxis: {type: "value", minInterval: 1, axisLabel: {color: tone.axis}, splitLine: {lineStyle: {color: tone.split}}},
    yAxis: {
      type: "category",
      inverse: true,
      data: rows.map((movie) => movie.title_zh || movie.title),
      axisLine: {lineStyle: {color: tone.axisLine}},
      axisTick: {show: false},
      axisLabel: {color: tone.axis, width: compact ? 95 : 230, overflow: "truncate"},
    },
    series: [{
      type: "bar",
      data: rows.map((movie) => movie.rating_count),
      itemStyle: {color: tone.bar, borderRadius: [0, 4, 4, 0]},
      label: {show: true, position: "right", color: tone.label},
    }],
  }, {notMerge: true});
}

render();
window.addEventListener("resize", () => chart.resize());
document.addEventListener("themechange", render);

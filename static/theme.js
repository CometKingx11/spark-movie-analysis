// 浅色 / 深色影院模式切换。只改 <html data-theme>，配色全部由 app.css 的变量接管。
// 图表不靠 CSS，analysis.js 与 dashboard.js 监听 themechange 事件后按新主题重绘。
(function () {
  const root = document.documentElement;
  const button = document.getElementById("theme-toggle");
  const STORAGE_KEY = "movielens-theme";

  function isDark() {
    return root.dataset.theme === "dark";
  }

  function label() {
    if (!button) return;
    const dark = isDark();
    button.setAttribute("aria-pressed", String(dark));
    button.title = dark ? "切换到浅色模式" : "切换到深色影院模式";
  }

  function apply(theme) {
    if (theme === "dark") root.dataset.theme = "dark";
    else delete root.dataset.theme;
    label();
    document.dispatchEvent(new CustomEvent("themechange", {detail: {theme}}));
  }

  if (button) {
    label();
    button.addEventListener("click", () => {
      const next = isDark() ? "light" : "dark";
      try {
        localStorage.setItem(STORAGE_KEY, next);
      } catch (error) {
        // 隐私模式下 localStorage 可能不可写，本次切换仍然生效。
      }
      apply(next);
    });
  }

  // 其他标签页切换了主题时保持一致。
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY && event.newValue) apply(event.newValue);
  });
})();

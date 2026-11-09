// Тема применяется до первой отрисовки (скрипт подключён синхронно в <head>), чтобы не было мигания.
// Без сохранённого выбора тема берётся из системы (prefers-color-scheme).
(function () {
  "use strict";
  var theme = null;
  try { theme = localStorage.getItem("theme"); } catch (e) { theme = null; }
  if (theme === "light" || theme === "dark") document.documentElement.setAttribute("data-theme", theme);
})();

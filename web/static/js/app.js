// Скрипт сайта: тема, фильтры, подсветка кода, формулы, отметки, заметки, позиция видео.
// Без фреймворков; все запросы — к локальному API сайта.
(function () {
  "use strict";
  const root = document.documentElement;
  const THEMES = ["system", "light", "dark"];
  const THEME_TITLES = { system: "Тема: как в системе", light: "Тема: светлая", dark: "Тема: тёмная" };
  const VIDEO_SAVE_INTERVAL_MS = 5000;
  const TEXT_SAVE_DELAY_MS = 600;

  // ---- тема: системная → светлая → тёмная ------------------------------------
  function storedTheme() {
    try { return localStorage.getItem("theme") || "system"; } catch (e) { return "system"; }
  }
  function isDark() {
    const theme = root.getAttribute("data-theme");
    if (theme) return theme === "dark";
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  function applyCodeTheme() {
    const light = document.getElementById("hl-light");
    const dark = document.getElementById("hl-dark");
    if (light && dark) { light.disabled = isDark(); dark.disabled = !isDark(); }
  }
  function applyTheme(theme) {
    if (theme === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", theme);
    try { localStorage.setItem("theme", theme); } catch (e) { /* хранилище недоступно — тема не запоминается */ }
    const toggle = document.getElementById("theme-toggle");
    if (toggle) toggle.title = THEME_TITLES[theme];
    applyCodeTheme();
  }
  const toggle = document.getElementById("theme-toggle");
  if (toggle) {
    toggle.title = THEME_TITLES[storedTheme()] || THEME_TITLES.system;
    toggle.addEventListener("click", function () {
      const next = THEMES[(THEMES.indexOf(storedTheme()) + 1) % THEMES.length];
      applyTheme(next);
    });
  }
  applyCodeTheme();
  if (window.matchMedia) window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyCodeTheme);

  // ---- полосы прогресса (ширина задаётся скриптом) -----------------------------
  document.querySelectorAll(".bar span[data-pct]").forEach(function (el) {
    el.style.width = Math.max(0, Math.min(100, Number(el.dataset.pct) || 0)) + "%";
  });

  // ---- фильтры и сортируемые таблицы -----------------------------------------
  const courseFilter = document.getElementById("course-filter");
  if (courseFilter) courseFilter.addEventListener("input", function () {
    const query = courseFilter.value.toLowerCase();
    document.querySelectorAll(".card").forEach(function (card) { card.hidden = query && !card.dataset.title.includes(query); });
  });
  const tableFilter = document.getElementById("table-filter");
  if (tableFilter) tableFilter.addEventListener("input", function () {
    const query = tableFilter.value.toLowerCase();
    document.querySelectorAll("table.sortable tbody tr").forEach(function (row) {
      row.hidden = query && !row.textContent.toLowerCase().includes(query);
    });
  });
  document.querySelectorAll("table.sortable").forEach(function (table) {
    const body = table.tBodies[0];
    table.querySelectorAll("th").forEach(function (header, index) {
      header.addEventListener("click", function () {
        const ascending = header.getAttribute("aria-sort") !== "ascending";
        table.querySelectorAll("th").forEach(function (other) { other.removeAttribute("aria-sort"); });
        header.setAttribute("aria-sort", ascending ? "ascending" : "descending");
        const isNumber = header.dataset.type === "n";
        function value(row) {
          const cell = row.cells[index];
          return cell.dataset.v !== undefined ? cell.dataset.v : cell.textContent.trim();
        }
        Array.from(body.rows).sort(function (a, b) {
          if (isNumber) {
            const difference = (parseFloat(value(a)) || 0) - (parseFloat(value(b)) || 0);
            return ascending ? difference : -difference;
          }
          return ascending ? value(a).localeCompare(value(b), "ru") : value(b).localeCompare(value(a), "ru");
        }).forEach(function (row) { body.appendChild(row); });
      });
    });
  });

  // ---- код: подсветка и кнопка «Копировать» -----------------------------------
  if (window.hljs) {
    document.querySelectorAll("pre code:not(.nohighlight)").forEach(function (el) { window.hljs.highlightElement(el); });
  }
  function copyText(text, done) {
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(done); return; }
    const area = document.createElement("textarea");
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
    done();
  }
  document.querySelectorAll(".step pre, .notebook pre").forEach(function (pre) {
    const code = pre.querySelector("code") || pre;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "copy";
    button.textContent = "Копировать";
    button.addEventListener("click", function () {
      copyText(code.innerText, function () {
        button.textContent = "Скопировано";
        setTimeout(function () { button.textContent = "Копировать"; }, 1500);
      });
    });
    pre.appendChild(button);
  });

  // ---- формулы KaTeX ------------------------------------------------------------
  if (window.renderMathInElement) {
    document.querySelectorAll(".content, .task").forEach(function (el) {
      // В Markdown ноутбуков формулы пишут в $...$, в шагах Stepik — в \( \) и \[ \]
      const dollar = el.classList.contains("notebook") ? [{ left: "$", right: "$", display: false }] : [];
      window.renderMathInElement(el, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "\\[", right: "\\]", display: true },
          { left: "\\(", right: "\\)", display: false },
        ].concat(dollar),
        throwOnError: false,
      });
    });
  }

  // ---- страница шага -------------------------------------------------------------
  const step = document.getElementById("step");
  if (!step) return;
  const stepId = Number(step.dataset.step);
  const courseId = Number(step.dataset.course);
  const status = document.getElementById("save-status");

  // Заголовок X-Requested-With обязателен: без него сайт отклоняет изменяющие запросы (защита от чужих форм)
  function put(url, body) {
    return fetch(url, {
      method: "PUT",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(body),
    });
  }
  function showStatus(text) { if (status) status.textContent = text; }

  put("/api/last-viewed/" + courseId, { step_id: stepId });

  document.addEventListener("keydown", function (event) {
    const tag = (event.target.tagName || "").toLowerCase();
    const isTyping = tag === "textarea" || tag === "input" || tag === "select";
    if (isTyping || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === "ArrowLeft" && step.dataset.prev) location.href = step.dataset.prev;
    if (event.key === "ArrowRight" && step.dataset.next) location.href = step.dataset.next;
  });

  const passed = document.getElementById("passed");
  if (passed) passed.addEventListener("change", function () {
    put("/api/progress/" + stepId, { passed: passed.checked })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        const item = document.querySelector(".step-list li.current");
        if (item) item.classList.toggle("done", Boolean(data.passed));
        showStatus("Отметка сохранена");
      })
      .catch(function () { showStatus("Ошибка сохранения отметки"); });
  });

  document.querySelectorAll("textarea[data-api]").forEach(function (area) {
    let timer = null;
    area.addEventListener("input", function () {
      showStatus("…");
      clearTimeout(timer);
      timer = setTimeout(function () {
        put(area.dataset.api, { text: area.value })
          .then(function (response) { showStatus(response.ok ? "Сохранено" : "Ошибка сохранения"); })
          .catch(function () { showStatus("Ошибка сохранения"); });
      }, TEXT_SAVE_DELAY_MS);
    });
  });

  const player = document.getElementById("player");
  const speed = document.getElementById("speed");
  if (!player) return;
  let rate = 1;
  try { rate = parseFloat(localStorage.getItem("videoRate")) || 1; } catch (e) { rate = 1; }
  player.playbackRate = rate;
  if (speed) {
    speed.value = String(rate);
    speed.addEventListener("change", function () {
      player.playbackRate = parseFloat(speed.value);
      try { localStorage.setItem("videoRate", speed.value); } catch (e) { /* скорость не запоминается */ }
    });
  }
  const start = parseFloat(player.dataset.start) || 0;
  player.addEventListener("loadedmetadata", function () {
    if (start > 1 && start < player.duration - 3) player.currentTime = start;
  });
  let lastSave = 0;
  function savePosition(force) {
    const now = Date.now();
    if (!force && now - lastSave < VIDEO_SAVE_INTERVAL_MS) return;
    lastSave = now;
    put("/api/video-position/" + stepId, { seconds: player.ended ? 0 : player.currentTime });
  }
  player.addEventListener("timeupdate", function () { savePosition(false); });
  player.addEventListener("pause", function () { savePosition(true); });
  player.addEventListener("ended", function () { savePosition(true); });
})();

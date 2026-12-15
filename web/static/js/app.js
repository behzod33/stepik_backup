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
  // Подсветка кода и значок вкладки меняются вместе с темой; логотип в шапке меняет CSS
  function applyThemeAssets() {
    const favicon = document.getElementById("favicon");
    if (favicon) favicon.href = "/static/img/stepik-icon-" + (isDark() ? "dark" : "light") + ".svg";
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
    applyThemeAssets();
  }
  const toggle = document.getElementById("theme-toggle");
  if (toggle) {
    toggle.title = THEME_TITLES[storedTheme()] || THEME_TITLES.system;
    toggle.addEventListener("click", function () {
      const next = THEMES[(THEMES.indexOf(storedTheme()) + 1) % THEMES.length];
      applyTheme(next);
    });
  }
  applyThemeAssets();
  if (window.matchMedia) window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyThemeAssets);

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
  const courseSort = document.getElementById("course-sort");
  if (courseSort) courseSort.addEventListener("change", function () {
    const key = courseSort.value;
    const cards = Array.from(document.querySelectorAll(".cards .card"));
    cards.sort(function (a, b) {
      // почти пройденные и лучшие по оценке — сверху; полностью пройденные курсы — в конце списка по прогрессу
      const score = function (card) {
        const value = Number(card.dataset[key]);
        return key === "percent" && value === 100 ? -1 : value;
      };
      if (key === "percent" || key === "rating") return score(b) - score(a) || a.dataset.title.localeCompare(b.dataset.title, "ru");
      return a.dataset[key].localeCompare(b.dataset[key], "ru") || a.dataset.title.localeCompare(b.dataset.title, "ru");
    });
    cards.forEach(function (card) { card.parentElement.append(card); });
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
  function highlightCode(container) {
    if (!window.hljs) return;
    container.querySelectorAll("pre code:not(.nohighlight)").forEach(function (el) { window.hljs.highlightElement(el); });
  }
  highlightCode(document);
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
  function renderFormulas(el) {
    if (!window.renderMathInElement) return;
    // $...$ — в тексте шагов, ноутбуках и своих заданиях; в примерах и решениях $ остаётся обычным символом
    const hasDollar = el.classList.contains("notebook") || el.closest(".dollar-math, .own-task");
    const dollar = hasDollar ? [{ left: "$", right: "$", display: false }] : [];
    window.renderMathInElement(el, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "\\[", right: "\\]", display: true },
        { left: "\\(", right: "\\)", display: false },
      ].concat(dollar),
      throwOnError: false,
    });
  }
  document.querySelectorAll(".content, .task:not(.own-task):not(.form)").forEach(renderFormulas);
  // Нужна предпросмотру в редакторе: текст там появляется после загрузки страницы
  window.renderSiteContent = function (el) { highlightCode(el); renderFormulas(el); };

  // ---- страница шага -------------------------------------------------------------
  const step = document.getElementById("step");
  if (!step) return;
  const stepId = Number(step.dataset.step);
  const courseId = Number(step.dataset.course);
  const status = document.getElementById("save-status");

  // Заголовок X-Requested-With обязателен: без него сайт отклоняет изменяющие запросы (защита от чужих форм)
  function put(url, body) { return send("PUT", url, body); }
  function send(method, url, body) {
    return fetch(url, {
      method: method,
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(body),
    });
  }
  function showStatus(text) { if (status) status.textContent = text; }

  function markPin(isPassed) {
    const pin = document.querySelector(".pin.current");
    if (pin) pin.classList.toggle("done", Boolean(isPassed));
  }

  // ---- меню курса: текущий урок виден сразу, на телефоне меню открывается кнопкой ----
  const sidebar = document.getElementById("sidebar");
  const menuToggle = document.getElementById("menu-toggle");
  const currentLesson = sidebar.querySelector(".current");
  if (currentLesson) sidebar.scrollTop = currentLesson.offsetTop - sidebar.clientHeight / 2;
  const currentPin = document.querySelector(".pin.current");
  if (currentPin) currentPin.parentElement.scrollLeft = currentPin.offsetLeft - currentPin.parentElement.clientWidth / 2;
  function setMenu(isOpen) {
    document.body.classList.toggle("menu-open", isOpen);
    menuToggle.setAttribute("aria-expanded", String(isOpen));
    if (isOpen && currentLesson) sidebar.scrollTop = currentLesson.offsetTop - sidebar.clientHeight / 2;
  }
  menuToggle.addEventListener("click", function () { setMenu(!document.body.classList.contains("menu-open")); });
  document.addEventListener("keydown", function (event) { if (event.key === "Escape") setMenu(false); });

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
        markPin(data.passed);
        showStatus("Отметка сохранена");
      })
      .catch(function () { showStatus("Ошибка сохранения отметки"); });
  });

  // ---- задание своего урока: ответ проверяет сервер -----------------------------
  const task = document.getElementById("own-task");
  const orderList = task && task.querySelector(".order-list");
  if (orderList) orderList.addEventListener("click", function (event) {
    const button = event.target.closest("button[data-offset]");
    if (!button) return;
    const slots = Array.from(orderList.querySelectorAll(".order-slot"));
    const index = slots.indexOf(button.closest("li").querySelector(".order-slot"));
    const target = index + Number(button.dataset.offset);
    if (!slots[target]) return;
    const moved = slots[index].firstElementChild;
    slots[index].append(slots[target].firstElementChild);
    slots[target].append(moved);
    document.getElementById("task-result").textContent = "";
    // фокус переходит за элементом, чтобы двигать его дальше с клавиатуры; у крайнего — на другую кнопку
    const buttons = Array.from(orderList.children[target].querySelectorAll("button"));
    const same = buttons.find(function (item) { return item.dataset.offset === button.dataset.offset; });
    (same.disabled ? buttons.find(function (item) { return !item.disabled; }) : same).focus();
  });
  function readAnswer() {
    if (orderList) {
      const values = Array.from(orderList.querySelectorAll(".order-value"));
      return { order: values.map(function (value) { return Number(value.dataset.index); }) };
    }
    if (task.elements.text) return { text: task.elements.text.value };
    const inputs = Array.from(task.querySelectorAll("input[name=choice]"));
    return { choices: inputs.map(function (input) { return input.checked; }) };
  }
  // Текст ответа вставляется как текст. Подсказку и пояснение сервер уже очистил
  function showTaskText(id, html) {
    const block = document.getElementById(id);
    const content = block.querySelector(".content");
    block.hidden = !html;
    content.innerHTML = html || "";
    if (html) window.renderSiteContent(content);
  }
  function addSpan(parent, className, text) {
    const span = document.createElement("span");
    span.className = className;
    span.textContent = text;
    parent.append(span, " ");
  }
  function showTaskState(state) {
    const hasLimit = state.attempts_left !== null;
    document.getElementById("task-points").textContent = "Баллы: " + state.points + " из " + state.max_points;
    document.getElementById("task-left").textContent = hasLimit ? "Осталось попыток: " + state.attempts_left : "";
    task.querySelector("button[type=submit]").disabled = state.attempts_left === 0;
    showTaskText("task-hint", state.hint);
    showTaskText("task-explanation", state.explanation);
    const history = document.getElementById("task-history");
    const items = state.attempts.map(function (attempt) {
      const item = document.createElement("li");
      addSpan(item, "muted", attempt.time);
      addSpan(item, attempt.is_correct ? "status-correct" : "status-wrong", attempt.is_correct ? "верно" : "неверно");
      addSpan(item, "", attempt.answer);
      return item;
    });
    history.querySelector(".attempts").replaceChildren(...items);
    history.hidden = items.length === 0;
  }
  if (task) task.addEventListener("submit", function (event) {
    event.preventDefault();
    const result = document.getElementById("task-result");
    const answer = readAnswer();
    if (answer.choices && !answer.choices.includes(true)) {
      result.className = "";
      result.textContent = "Выберите вариант ответа";
      return;
    }
    send("POST", "/api/tasks/" + stepId + "/check", answer)
      .then(function (response) {
        return response.json().then(function (data) {
          if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Не удалось проверить ответ");
          return data;
        });
      })
      .then(function (data) {
        const isOver = data.state.attempts_left === 0;
        result.className = data.correct ? "status-correct" : "status-wrong";
        result.textContent = data.correct ? "Верно!" : (isOver ? "Неверно. Попытки закончились" : "Неверно. Попробуйте ещё раз");
        showTaskState(data.state);
        if (data.correct) { passed.checked = true; markPin(true); }
      })
      .catch(function (error) { result.className = "status-wrong"; result.textContent = error.message; });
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

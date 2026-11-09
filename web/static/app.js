(function () {
  "use strict";
  const root = document.documentElement;

  // ---- theme -------------------------------------------------------------
  function effectiveTheme() {
    const t = root.getAttribute("data-theme");
    if (t) return t;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  function applyCodeTheme() {
    const dark = effectiveTheme() === "dark";
    const l = document.getElementById("hl-light"), d = document.getElementById("hl-dark");
    if (l && d) { l.disabled = dark; d.disabled = !dark; }
  }
  applyCodeTheme();
  const toggle = document.getElementById("theme-toggle");
  if (toggle) toggle.addEventListener("click", function () {
    const next = effectiveTheme() === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    try { localStorage.setItem("theme", next); } catch (e) {}
    applyCodeTheme();
  });

  // ---- progress bars (no inline styles: CSP) -----------------------------
  document.querySelectorAll(".bar span[data-pct]").forEach(function (el) {
    el.style.width = Math.max(0, Math.min(100, +el.dataset.pct || 0)) + "%";
  });

  // ---- filters & sortable tables -----------------------------------------
  const courseFilter = document.getElementById("course-filter");
  if (courseFilter) courseFilter.addEventListener("input", function () {
    const q = courseFilter.value.toLowerCase();
    document.querySelectorAll(".card").forEach(function (c) { c.hidden = q && !c.dataset.title.includes(q); });
  });
  const tableFilter = document.getElementById("table-filter");
  if (tableFilter) tableFilter.addEventListener("input", function () {
    const q = tableFilter.value.toLowerCase();
    document.querySelectorAll("table.sortable tbody tr").forEach(function (r) { r.hidden = q && !r.textContent.toLowerCase().includes(q); });
  });
  document.querySelectorAll("table.sortable").forEach(function (t) {
    const tb = t.tBodies[0];
    t.querySelectorAll("th").forEach(function (th, i) {
      th.addEventListener("click", function () {
        const asc = th.getAttribute("aria-sort") !== "ascending";
        t.querySelectorAll("th").forEach(function (h) { h.removeAttribute("aria-sort"); });
        th.setAttribute("aria-sort", asc ? "ascending" : "descending");
        const num = th.dataset.type === "n";
        const v = function (r) { const c = r.cells[i]; return c.dataset.v !== undefined ? c.dataset.v : c.textContent.trim(); };
        Array.from(tb.rows).sort(function (a, b) {
          let x = v(a), y = v(b);
          if (num) { x = parseFloat(x) || 0; y = parseFloat(y) || 0; return asc ? x - y : y - x; }
          return asc ? x.localeCompare(y, "ru") : y.localeCompare(x, "ru");
        }).forEach(function (r) { tb.appendChild(r); });
      });
    });
  });

  // ---- code: highlight + copy buttons ------------------------------------
  if (window.hljs) {
    document.querySelectorAll("pre code:not(.nohighlight)").forEach(function (el) {
      try { window.hljs.highlightElement(el); } catch (e) {}
    });
  }
  document.querySelectorAll(".step pre").forEach(function (pre) {
    const btn = document.createElement("button");
    btn.type = "button"; btn.className = "copy"; btn.textContent = "Копировать";
    btn.addEventListener("click", function () {
      const text = pre.innerText.replace(/Копировать$|Скопировано$/, "");
      const done = function () { btn.textContent = "Скопировано"; setTimeout(function () { btn.textContent = "Копировать"; }, 1500); };
      if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done);
      else { const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove(); done(); }
    });
    pre.appendChild(btn);
  });

  // ---- math ----------------------------------------------------------------
  if (window.renderMathInElement) {
    document.querySelectorAll(".content, .task").forEach(function (el) {
      // Jupyter Markdown uses $...$ for inline math; Stepik steps use \( \) and \[ \]
      const inlineDollar = el.classList.contains("notebook") ? [{ left: "$", right: "$", display: false }] : [];
      window.renderMathInElement(el, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "\\[", right: "\\]", display: true },
          { left: "\\(", right: "\\)", display: false },
        ].concat(inlineDollar),
        throwOnError: false,
      });
    });
  }

  // ---- step page -----------------------------------------------------------
  const step = document.getElementById("step");
  if (!step) return;
  const ids = { course_id: +step.dataset.course, lesson_id: +step.dataset.lesson, step_id: +step.dataset.step };
  function post(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(body),
    });
  }

  document.addEventListener("keydown", function (e) {
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "textarea" || tag === "input" || tag === "select" || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === "ArrowLeft" && step.dataset.prev) location.href = step.dataset.prev;
    if (e.key === "ArrowRight" && step.dataset.next) location.href = step.dataset.next;
  });

  const done = document.getElementById("done");
  if (done) done.addEventListener("change", function () {
    post("/api/progress", Object.assign({ done: done.checked }, ids)).then(function () {
      const li = document.querySelector(".step-list li.current");
      if (li) li.classList.toggle("done", done.checked);
    });
  });

  const note = document.getElementById("note"), status = document.getElementById("note-status");
  let timer = null;
  if (note) note.addEventListener("input", function () {
    status.textContent = "…";
    clearTimeout(timer);
    timer = setTimeout(function () {
      post("/api/note", { course_id: ids.course_id, step_id: ids.step_id, text: note.value })
        .then(function (r) { status.textContent = r.ok ? "Сохранено" : "Ошибка сохранения"; })
        .catch(function () { status.textContent = "Ошибка сохранения"; });
    }, 600);
  });

  const player = document.getElementById("player"), speed = document.getElementById("speed");
  if (player) {
    let rate = 1;
    try { rate = parseFloat(localStorage.getItem("videoRate")) || 1; } catch (e) {}
    player.playbackRate = rate;
    if (speed) {
      speed.value = String(rate);
      speed.addEventListener("change", function () {
        player.playbackRate = parseFloat(speed.value);
        try { localStorage.setItem("videoRate", speed.value); } catch (e) {}
      });
    }
    const start = parseFloat(player.dataset.start) || 0;
    player.addEventListener("loadedmetadata", function () {
      if (start > 1 && start < player.duration - 3) player.currentTime = start;
    });
    let last = 0;
    const save = function (force) {
      const now = Date.now();
      if (!force && now - last < 5000) return;
      last = now;
      post("/api/video", { step_id: ids.step_id, seconds: player.ended ? 0 : player.currentTime });
    };
    player.addEventListener("timeupdate", function () { save(false); });
    player.addEventListener("pause", function () { save(true); });
    player.addEventListener("ended", function () { save(true); });
  }
})();

// Страница «Команды»: выбор команды и курсов, запуск, вывод, история и отчёты.
// Ссылки и «Повторить» только заполняют форму. Текст команд и отчётов вставляется через textContent.
(function () {
  "use strict";
  const POLL_INTERVAL_MS = 1000;
  const PREVIEW_DELAY_MS = 300;
  const MAX_SUGGESTIONS = 8;
  const MAX_ID_LENGTH = 12;
  const DEFAULT_COMMAND = "catalog";
  // Эти флаги нельзя включать вместе (раздел 13.2 ТЗ)
  const EXCLUSIVE_FLAGS = ["no_media", "no_video", "video_only"];

  const byId = function (id) { return document.getElementById(id); };
  const forms = Array.from(document.querySelectorAll("form.tool"));
  const navButtons = Array.from(document.querySelectorAll("[data-select]"));
  const courses = JSON.parse(byId("courses-data").textContent);
  const coursesById = new Map(courses.map(function (course) { return [String(course.id), course]; }));
  const pageTitle = document.title;

  function findForm(key) { return forms.find(function (form) { return form.dataset.command === key; }); }
  function getTitle(key) {
    const form = findForm(key);
    return form ? form.dataset.title : key;
  }
  function getCourseTitle(id) {
    const course = coursesById.get(id);
    return course ? course.title : "Курс " + id;
  }
  function normalize(text) { return text.toLowerCase().replace(/ё/g, "е"); }
  function createElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  // ---- запросы --------------------------------------------------------------------------
  async function send(url, options) {
    const response = await fetch(url, options);
    const data = await response.json().catch(function () { return null; });
    if (!response.ok || data === null) {
      throw new Error(data && typeof data.detail === "string" ? data.detail : "Сайт не смог выполнить запрос");
    }
    return data;
  }
  function post(url, body) {
    return send(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(body),
    });
  }
  async function copyText(text, button) {
    const label = button.dataset.label || button.textContent;
    button.dataset.label = label;
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "Скопировано";
    } catch (error) {
      button.textContent = "Не удалось скопировать";
    }
    setTimeout(function () { button.textContent = label; }, 1500);
  }

  // ---- выбор курсов -----------------------------------------------------------------------
  function createPicker(root) {
    const input = root.querySelector(".picker-search");
    const list = root.querySelector(".picker-list");
    const chips = root.querySelector(".chips");
    const value = root.querySelector("input[type=hidden]");
    const isSingle = "single" in root.dataset;
    const choices = courses.filter(function (course) { return course.is_local || !("localOnly" in root.dataset); });
    choices.forEach(function (course) { course.searchText = normalize(course.title + " " + course.id); });
    let ids = [];

    function changed() { root.dispatchEvent(new Event("input", { bubbles: true })); }
    function closeList() { list.hidden = true; }
    function setIds(newIds) {
      ids = Array.from(new Set(newIds)).filter(function (id) {
        return /^\d+$/.test(id) && id.length <= MAX_ID_LENGTH;
      });
      if (isSingle) ids = ids.slice(-1);
      value.value = ids.join(" ");
      chips.replaceChildren(...ids.map(function (id) {
        const chip = createElement("span", "chip", getCourseTitle(id));
        const remove = createElement("button", "", "✕");
        remove.type = "button";
        remove.setAttribute("aria-label", "Убрать: " + getCourseTitle(id));
        remove.addEventListener("click", function () {
          setIds(ids.filter(function (item) { return item !== id; }));
          changed();
          input.focus();
        });
        chip.append(remove);
        return chip;
      }));
    }
    function add(id) {
      setIds(ids.concat(id));
      input.value = "";
      closeList();
      changed();
      input.focus();
    }
    function findMatches() {
      const words = normalize(input.value).split(/\s+/).filter(Boolean);
      return choices.filter(function (course) {
        const isNew = !ids.includes(String(course.id));
        return isNew && words.every(function (word) { return course.searchText.includes(word); });
      }).slice(0, MAX_SUGGESTIONS);
    }
    function showList() {
      const options = findMatches().map(function (course) {
        const option = createElement("button", "", course.title);
        option.type = "button";
        option.append(createElement("small", "muted", "ID " + course.id + (course.is_local ? " · скачан" : "")));
        option.addEventListener("click", function () { add(String(course.id)); });
        return option;
      });
      const empty = createElement("p", "muted small", choices.length ? "Курсов не найдено" : "Курсов пока нет");
      list.replaceChildren(...(options.length ? options : [empty]));
      list.hidden = false;
    }
    input.addEventListener("focus", showList);
    // текст поиска — ещё не выбор курса, поэтому форма пока не меняется
    input.addEventListener("input", function (event) { event.stopPropagation(); showList(); });
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        const typed = input.value.trim().split(/[\s,]+/).filter(Boolean);
        const isIds = typed.length > 0 && typed.every(function (id) { return /^\d+$/.test(id); });
        const matches = input.value.trim() ? findMatches() : [];
        if (isIds) add(typed);
        else if (matches.length) add(String(matches[0].id));
      } else if (event.key === "Backspace" && !input.value && ids.length) {
        setIds(ids.slice(0, -1));
        changed();
      }
    });
    root.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !list.hidden) {
        event.preventDefault();
        input.focus();
        closeList();
        return;
      }
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      const items = [input].concat(Array.from(list.querySelectorAll("button")));
      const index = items.indexOf(document.activeElement);
      if (list.hidden || index === -1) return;
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      items[Math.max(0, Math.min(items.length - 1, index + step))].focus();
    });
    root.addEventListener("focusout", function (event) {
      if (!root.contains(event.relatedTarget)) closeList();
    });
    // в Safari кнопка не получает фокус по щелчку, и список закрылся бы раньше выбора
    list.addEventListener("mousedown", function (event) { event.preventDefault(); });
    root.picker = { setIds: setIds, hasText: function () { return input.value.trim() !== ""; }, clearText: function () { input.value = ""; } };
  }
  document.querySelectorAll(".course-picker").forEach(createPicker);

  // ---- форма команды ------------------------------------------------------------------------
  function readValues(form) {
    const values = {};
    form.querySelectorAll("[name]").forEach(function (field) {
      values[field.name] = field.type === "checkbox" ? field.checked : field.value;
    });
    return values;
  }
  function fillForm(form, values) {
    form.querySelectorAll("[name]").forEach(function (field) {
      const value = values[field.name];
      const picker = field.closest(".course-picker");
      if (picker) {
        picker.picker.setIds(String(value || "").split(/[\s,]+/).filter(Boolean));
        picker.picker.clearText();
      } else if (field.type === "checkbox") {
        field.checked = value === undefined ? field.dataset.default === "1" : value === true;
      } else {
        field.value = value || "";
        if (field.selectedIndex === -1) field.selectedIndex = 0;
      }
    });
    const advanced = form.querySelector(".tool-advanced");
    if (advanced) {
      // заполненные дополнительные параметры не должны остаться незамеченными
      advanced.open = Array.from(advanced.querySelectorAll("[name]")).some(function (field) {
        return field.type === "checkbox" ? field.checked : field.value !== "";
      });
    }
    updatePreview(form);
  }
  function showFormError(form, text) {
    const error = form.querySelector(".tool-error");
    error.textContent = text;
    error.hidden = !text;
  }
  function loadPreview(form, values) {
    return post("/api/tools/preview", { command: form.dataset.command, values: values });
  }
  let previewTimer = null;
  let previewNumber = 0;
  function updatePreview(form) {
    clearTimeout(previewTimer);
    const number = ++previewNumber;
    const button = form.querySelector(".copy-preview");
    button.disabled = true;
    previewTimer = setTimeout(function () {
      const show = function (text, isReady) {
        // ответ на прежний запрос не должен заменить новый
        if (number !== previewNumber) return;
        form.querySelector(".preview-text").textContent = text;
        button.disabled = !isReady;
      };
      loadPreview(form, readValues(form))
        .then(function (data) { show(data.text, true); })
        .catch(function (error) { show(error.message, false); });
    }, PREVIEW_DELAY_MS);
  }
  function selectCommand(key, shouldFocus) {
    const form = findForm(key) || findForm(DEFAULT_COMMAND);
    forms.forEach(function (item) { item.hidden = item !== form; });
    navButtons.forEach(function (button) {
      if (button.dataset.select === form.dataset.command) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    });
    history.replaceState(null, "", location.pathname + "?command=" + form.dataset.command);
    updatePreview(form);
    if (shouldFocus) {
      form.querySelector("h2").focus({ preventScroll: true });
      form.scrollIntoView({ block: "nearest" });
    }
    return form;
  }
  function prepareForm(key, values) {
    const form = selectCommand(key, true);
    showFormError(form, "");
    fillForm(form, values);
  }

  // ---- подтверждение и запуск ------------------------------------------------------------------
  const dialog = byId("confirm-dialog");
  function needsConfirm(form, values) {
    const flags = form.dataset.confirmFlags.split(",").filter(Boolean);
    const hasRiskyFlag = flags.some(function (name) { return values[name]; });
    return hasRiskyFlag || Boolean(form.dataset.confirm && !values.dry_run);
  }
  function confirmRun(form, values, command) {
    const picker = form.querySelector(".course-picker");
    const ids = (values.course_ids || "").split(" ").filter(Boolean);
    byId("confirm-title").textContent = form.dataset.title + "?";
    byId("confirm-text").textContent = form.dataset.confirm || "Команда может изменить файлы копий. Продолжить?";
    byId("confirm-courses").textContent = ids.length
      ? "Курсы (" + ids.length + "): " + ids.map(getCourseTitle).join("; ")
      : (picker ? "Курсы: все скачанные" : "");
    byId("confirm-command").textContent = command;
    dialog.returnValue = "cancel";
    dialog.showModal();
    return new Promise(function (resolve) {
      dialog.addEventListener("close", function () { resolve(dialog.returnValue === "run"); }, { once: true });
    });
  }
  let isBusy = false;
  let isStarting = false;
  function updateButtons() {
    forms.forEach(function (form) {
      const button = form.querySelector("button[type=submit]");
      button.disabled = isBusy || isStarting;
      button.textContent = isBusy ? "Дождитесь завершения команды" : "Запустить";
    });
  }
  async function startCommand(form) {
    if (isBusy || isStarting) return;
    const picker = form.querySelector(".course-picker");
    if (picker && picker.picker.hasText()) {
      // без этой проверки набранный, но не выбранный курс значил бы «все скачанные»
      showFormError(form, "Выберите курс из списка или очистите поле поиска");
      return;
    }
    const values = readValues(form);
    if (picker && "required" in picker.dataset && !values.course_ids) {
      showFormError(form, "Выберите курс");
      picker.querySelector(".picker-search").focus();
      return;
    }
    isStarting = true;
    updateButtons();
    showFormError(form, "");
    try {
      const preview = await loadPreview(form, values);
      const canRun = !needsConfirm(form, values) || await confirmRun(form, values, preview.text);
      if (canRun) {
        showJob(await post("/api/tools/run", { command: form.dataset.command, values: values }));
        byId("job").scrollIntoView({ block: "nearest" });
      }
    } catch (error) {
      showFormError(form, error.message);
    } finally {
      isStarting = false;
      updateButtons();
    }
  }
  forms.forEach(function (form) {
    form.addEventListener("submit", function (event) { event.preventDefault(); startCommand(form); });
    form.addEventListener("input", function (event) {
      if (EXCLUSIVE_FLAGS.includes(event.target.name) && event.target.checked) {
        EXCLUSIVE_FLAGS.forEach(function (name) {
          const field = form.elements[name];
          if (field && field !== event.target) field.checked = false;
        });
      }
      showFormError(form, "");
      updatePreview(form);
    });
    form.querySelector(".tool-reset").addEventListener("click", function () {
      showFormError(form, "");
      fillForm(form, {});
    });
    form.querySelector(".copy-preview").addEventListener("click", function (event) {
      copyText(form.querySelector(".preview-text").textContent, event.currentTarget);
    });
  });
  navButtons.forEach(function (button) {
    button.addEventListener("click", function () { selectCommand(button.dataset.select, true); });
  });
  byId("tool-filter").addEventListener("input", function (event) {
    const query = normalize(event.target.value.trim());
    navButtons.forEach(function (button) { button.hidden = !normalize(button.dataset.search).includes(query); });
    document.querySelectorAll(".tool-group").forEach(function (group) {
      group.hidden = !group.querySelector("[data-select]:not([hidden])");
    });
    byId("tool-filter-empty").hidden = navButtons.some(function (button) { return !button.hidden; });
  });

  // ---- вывод текущей команды -------------------------------------------------------------------
  const output = byId("job-output");
  let lastJob = null;
  let pollTimer = null;
  function formatSeconds(total) {
    const minutes = Math.floor(total / 60);
    return (minutes ? minutes + " мин " : "") + (total % 60) + " с";
  }
  function showJob(job) {
    const wasRunning = lastJob !== null && lastJob.is_running;
    const scrollTop = output.scrollTop;
    isBusy = job.is_running;
    byId("job").dataset.state = job.state;
    byId("job-title").textContent = job.title ? getTitle(job.title) : "Вывод";
    const status = byId("job-status");
    const text = job.title ? job.result : "Команды ещё не запускались";
    // программа чтения с экрана повторяла бы один и тот же текст каждую секунду
    if (status.textContent !== text) status.textContent = text;
    byId("job-time").textContent = job.title ? job.started_at + " · " + formatSeconds(job.seconds) : "";
    byId("job-progress").hidden = !job.is_running;
    byId("job-stop").hidden = !job.is_running;
    byId("job-copy").disabled = byId("job-save").disabled = !job.output;
    if (output.textContent !== job.output) {
      output.textContent = job.output;
      output.scrollTop = byId("job-follow").checked ? output.scrollHeight : scrollTop;
    }
    const isSuccess = job.state === "ok";
    const isDryRun = job.values.dry_run === true;
    const form = findForm(job.title);
    const resultUrl = form ? form.dataset.resultUrl : "";
    const result = byId("job-result");
    result.hidden = !(isSuccess && resultUrl && !isDryRun);
    if (resultUrl) result.href = resultUrl;
    // большой объём (состояние warning) — не ошибка: его можно подтвердить перед настоящим запуском
    byId("job-continue").hidden = job.is_running || !isDryRun || !["ok", "warning"].includes(job.state);
    showHistory(job.history);
    updateButtons();
    if (wasRunning && !job.is_running) {
      if (document.hidden) document.title = (isSuccess ? "✓ " : "! ") + job.result + " · " + pageTitle;
      loadReports();
    }
    lastJob = job;
    clearTimeout(pollTimer);
    if (job.is_running) pollTimer = setTimeout(loadJob, POLL_INTERVAL_MS);
  }
  function loadJob() {
    send("/api/tools/job").then(showJob).catch(function () {
      byId("job-status").textContent = "Нет связи с сайтом. Проверьте, что он запущен";
      clearTimeout(pollTimer);
      pollTimer = setTimeout(loadJob, POLL_INTERVAL_MS * 3);
    });
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) return;
    document.title = pageTitle;
    loadJob();
  });
  byId("job-stop").addEventListener("click", function (event) {
    const button = event.currentTarget;
    button.disabled = true;
    post("/api/tools/stop", {}).then(showJob)
      .catch(function (error) { byId("job-status").textContent = error.message; })
      .finally(function () { button.disabled = false; });
  });
  byId("job-continue").addEventListener("click", function () {
    prepareForm(lastJob.title, Object.assign({}, lastJob.values, { dry_run: false }));
  });
  byId("job-copy").addEventListener("click", function (event) { copyText(output.textContent, event.currentTarget); });
  byId("job-save").addEventListener("click", function () {
    const link = document.createElement("a");
    const url = URL.createObjectURL(new Blob([output.textContent], { type: "text/plain;charset=utf-8" }));
    link.href = url;
    link.download = "stepik_" + lastJob.title + ".txt";
    link.click();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  });

  // ---- история и отчёты --------------------------------------------------------------------------
  function createRun(run, details) {
    const item = createElement("li", "run");
    item.dataset.state = run.state;
    const head = createElement("div", "run-head");
    head.append(createElement("strong", "", run.heading), createElement("span", "run-state", run.result));
    item.append(head, createElement("p", "small muted", details.filter(Boolean).join(" · ")));
    return item;
  }
  function replaceItems(list, items, emptyText) {
    list.replaceChildren(...(items.length ? items : [createElement("li", "muted", emptyText)]));
  }
  let shownHistory = "";
  function showHistory(records) {
    const key = JSON.stringify(records);
    // если список не изменился, он не перерисовывается и фокус на кнопке не пропадает
    if (key === shownHistory) return;
    shownHistory = key;
    const items = records.map(function (record) {
      const ids = String(record.values.course_ids || "").split(" ").filter(Boolean);
      const names = ids.slice(0, 2).map(getCourseTitle).join(", ") + (ids.length > 2 ? " и ещё " + (ids.length - 2) : "");
      const title = getTitle(record.title) + (record.values.dry_run ? " (проверка)" : "");
      const item = createRun(Object.assign({ heading: title }, record), [record.started_at, record.duration, names]);
      const repeat = createElement("button", "link-btn", "Повторить");
      repeat.type = "button";
      repeat.setAttribute("aria-label", "Заполнить форму снова: " + title);
      repeat.addEventListener("click", function () { prepareForm(record.title, record.values); });
      item.append(repeat);
      return item;
    });
    replaceItems(byId("job-history"), items, "Запусков пока нет");
  }
  function showReports(reports) {
    const items = reports.map(function (report) {
      const heading = getTitle(report.command) + (report.is_dry_run ? " (проверка)" : "");
      const item = createRun(Object.assign({ heading: heading }, report), [
        report.started_at, report.duration, "курсов: " + report.courses,
        report.errors_count ? "ошибок: " + report.errors_count : "",
      ]);
      if (report.errors.length) {
        const details = createElement("details", "small");
        const list = createElement("ul");
        const isCut = report.errors_count > report.errors.length;
        details.append(createElement("summary", "", isCut ? "Первые ошибки" : "Ошибки"), list);
        list.append(...report.errors.map(function (text) { return createElement("li", "", text); }));
        item.append(details);
      }
      return item;
    });
    replaceItems(byId("reports"), items, "Отчётов пока нет");
  }
  function loadReports() {
    send("/api/tools/reports").then(showReports)
      .catch(function (error) { replaceItems(byId("reports"), [], error.message); });
  }
  byId("reports-reload").addEventListener("click", loadReports);

  // ---- начало: команда и курсы из адреса; запуска здесь нет -----------------------------------------
  const params = new URLSearchParams(location.search);
  const initialForm = selectCommand(params.get("command") || DEFAULT_COMMAND, false);
  if (params.get("ids") && initialForm.querySelector(".course-picker")) {
    fillForm(initialForm, { course_ids: params.get("ids") });
  }
  loadJob();
  loadReports();
})();

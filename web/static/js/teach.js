// Редактор своих курсов: формы, порядок, импорт файлов, содержимое шага. Запросы — только к этому сайту.
(function () {
  "use strict";
  const status = document.getElementById("teach-status");
  const editor = document.getElementById("step-editor");
  const MAX_ROWS = 20;
  let isDirty = false;
  let activeUploads = 0;

  function show(text, isError) {
    status.textContent = text;
    status.classList.toggle("status-wrong", Boolean(isError));
  }
  function readError(data) {
    if (data && Array.isArray(data.detail)) return "Проверьте, что все поля заполнены правильно";
    return (data && data.detail) || "Не удалось сохранить";
  }
  // Заголовок X-Requested-With обязателен: без него сайт отклоняет изменяющие запросы
  async function send(url, method, body, contentType) {
    const response = await fetch(url, {
      method: method,
      headers: { "Content-Type": contentType || "application/json", "X-Requested-With": "fetch" },
      body: contentType ? body : JSON.stringify(body || {}),
    });
    const data = await response.json().catch(function () { return null; });
    if (!response.ok) throw new Error(readError(data));
    return data;
  }
  async function run(button, action) {
    if (button) button.disabled = true;
    try {
      await action();
    } catch (error) {
      show(error.message || "Сайт не отвечает", true);
    } finally {
      if (button) button.disabled = false;
    }
  }
  function canLeave() {
    return (!isDirty && !activeUploads) || window.confirm("Есть несохранённые изменения. Уйти без сохранения?");
  }
  function open(url) {
    isDirty = false;
    activeUploads = 0;
    if (url) location.href = url;
    else location.reload();
  }

  document.querySelectorAll("form[data-api]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!canLeave()) return;
      run(event.submitter, async function () {
        open((await send(form.dataset.api, form.dataset.method, Object.fromEntries(new FormData(form)))).url);
      });
    });
  });
  document.querySelectorAll("button[data-api]").forEach(function (button) {
    button.addEventListener("click", function () {
      if (button.dataset.confirm && !window.confirm(button.dataset.confirm)) return;
      if (!canLeave()) return;
      const body = {};
      if (button.dataset.offset) body.offset = Number(button.dataset.offset);
      if (button.dataset.type) body.type = button.dataset.type;
      run(button, async function () { open((await send(button.dataset.api, button.dataset.method, body)).url); });
    });
  });
  document.querySelectorAll("form[data-import]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      run(event.submitter, async function () {
        const file = form.elements.file.files[0];
        open((await send(form.dataset.import, "POST", { file_name: file.name, text: await file.text() })).url);
      });
    });
  });
  document.querySelectorAll("form[data-copy]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      run(event.submitter, async function () {
        const ids = form.elements.lesson.value.split(":").map(Number);
        open((await send(form.dataset.copy, "POST", { course_id: ids[0], lesson_id: ids[1] })).url);
      });
    });
  });

  // ---- содержимое шага ---------------------------------------------------------
  if (!editor) return;
  const text = document.getElementById("step-text");
  const rows = document.getElementById("task-rows");
  const multiple = editor.elements.is_multiple;

  window.addEventListener("beforeunload", function (event) {
    if (isDirty || activeUploads) event.preventDefault();
  });
  editor.addEventListener("input", function (event) {
    if (event.target.type !== "file") isDirty = true;
  });

  // Полностью пустые строки не отправляются, остальные проверяет сервер
  function readRows() {
    const values = Array.from(rows.children).map(function (row) {
      const inputs = row.querySelectorAll("input, textarea");
      // в примерах важны пробелы и переводы строк, поэтому они не обрезаются
      if (rows.dataset.kind === "samples") return { input: inputs[0].value, output: inputs[1].value };
      if (rows.dataset.kind === "pairs") return { first: inputs[0].value.trim(), second: inputs[1].value.trim() };
      return { text: inputs[1].value.trim(), is_correct: inputs[0].checked };
    });
    return values.filter(function (value) { return value.text || value.first || value.second || value.input || value.output; });
  }
  function readDraft() {
    const fields = editor.elements;
    const draft = { format: fields.format.value, text: text.value };
    if (multiple) draft.is_multiple = multiple.checked;
    if (fields.is_case_sensitive) draft.is_case_sensitive = fields.is_case_sensitive.checked;
    if (fields.video_url) draft.video_url = fields.video_url.value;
    if (fields.number) {
      draft.number = fields.number.value === "" ? null : Number(fields.number.value);
      draft.tolerance = Number(fields.tolerance.value);
    }
    if (fields.code_template) draft.code_template = fields.code_template.value;
    editor.querySelectorAll("[data-number]").forEach(function (input) { draft[input.name] = Number(input.value); });
    editor.querySelectorAll("[data-text]").forEach(function (area) { draft[area.name] = area.value; });
    if (rows) draft[rows.dataset.kind] = readRows();
    editor.querySelectorAll("textarea[data-lines]").forEach(function (area) {
      draft[area.name] = area.value.split("\n").map(function (line) { return line.trim(); }).filter(Boolean);
    });
    return draft;
  }
  editor.addEventListener("submit", function (event) {
    event.preventDefault();
    if (activeUploads) { show("Дождитесь окончания загрузки файла", true); return; }
    const body = readDraft();
    const shouldView = event.submitter && event.submitter.value === "view";
    run(event.submitter, async function () {
      isDirty = false;
      try {
        await send(editor.dataset.save, "PUT", body);
      } catch (error) {
        isDirty = true;
        throw error;
      }
      if (shouldView && !isDirty) open(editor.dataset.view);
      else show("Сохранено");
    });
  });

  document.getElementById("preview-button").addEventListener("click", function (event) {
    run(event.currentTarget, async function () {
      // заданию для предпросмотра не нужны правильные ответы, поэтому отправляется только текст
      const body = { format: editor.elements.format.value, text: text.value };
      const content = document.getElementById("preview-content");
      content.innerHTML = (await send(editor.dataset.preview, "POST", body)).html;
      window.renderSiteContent(content);
      const panel = document.getElementById("preview");
      panel.hidden = false;
      panel.scrollIntoView({ block: "nearest" });
    });
  });

  function upload(input, onDone) {
    const file = input.files[0];
    if (!file) return;
    run(input, async function () {
      activeUploads += 1;
      show("Загружается: " + file.name);
      try {
        const url = editor.dataset.files + "?name=" + encodeURIComponent(file.name);
        onDone((await send(url, "PUT", file, "application/octet-stream")).url, file);
        isDirty = true;
        show("Файл загружен. Сохраните шаг");
      } finally {
        activeUploads -= 1;
        input.value = "";
      }
    });
  }
  function escapeHtml(value) {
    const element = document.createElement("span");
    element.textContent = value;
    return element.innerHTML.replace(/"/g, "&quot;");
  }
  function buildLink(url, file) {
    const isImage = url.includes("/images/");
    if (editor.elements.format.value === "html") {
      const name = escapeHtml(file.name);
      return isImage ? '<img src="' + url + '" alt="' + name + '">' : '<a href="' + url + '">' + name + "</a>";
    }
    return (isImage ? "!" : "") + "[" + file.name.replace(/[\[\]\\]/g, "\\$&") + "](" + url + ")";
  }
  const attach = document.getElementById("attach-file");
  attach.addEventListener("change", function () {
    upload(attach, function (url, file) {
      text.setRangeText("\n" + buildLink(url, file) + "\n", text.selectionStart, text.selectionEnd, "end");
    });
  });
  const video = document.getElementById("video-file");
  if (video) video.addEventListener("change", function () {
    upload(video, function (url, file) {
      editor.elements.video_url.value = url;
      document.getElementById("video-name").textContent = "Добавлено: " + file.name;
    });
  });

  if (!rows) return;
  rows.addEventListener("click", function (event) {
    const button = event.target.closest("button");
    if (!button) return;
    button.parentElement.remove();
    isDirty = true;
  });
  // если правильный ответ один, отметка нового варианта снимает прежнюю
  rows.addEventListener("change", function (event) {
    const isCheck = event.target.type === "checkbox" && event.target.checked;
    if (!isCheck || multiple.checked) return;
    rows.querySelectorAll("input[type=checkbox]").forEach(function (input) {
      if (input !== event.target) input.checked = false;
    });
  });
  document.getElementById("add-row").addEventListener("click", function () {
    if (rows.children.length >= MAX_ROWS) { show("Можно добавить не больше " + MAX_ROWS + " строк", true); return; }
    rows.append(document.getElementById("row-template").content.cloneNode(true));
    isDirty = true;
    rows.lastElementChild.querySelector("input[type=text], textarea").focus();
  });
})();

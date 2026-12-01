// Страница «Команды»: запуск и остановка команд, вывод текущей команды.
(function () {
  "use strict";
  const POLL_INTERVAL_MS = 1000;
  const statusLine = document.getElementById("job-status");
  const output = document.getElementById("job-output");
  const stopButton = document.getElementById("job-stop");
  const forms = Array.from(document.querySelectorAll("form.tool"));
  let pollTimer = null;

  function getTitle(key) {
    const form = forms.find(function (item) { return item.dataset.command === key; });
    return form ? form.dataset.title : key;
  }

  function describe(job) {
    if (!job.title) return "Команды ещё не запускались";
    if (job.is_running) return getTitle(job.title) + ": выполняется…";
    if (job.is_stopped) return getTitle(job.title) + ": остановлено";
    return getTitle(job.title) + ": завершено, код " + job.exit_code;
  }

  function showJob(job) {
    const isAtBottom = output.scrollTop + output.clientHeight >= output.scrollHeight - 5;
    statusLine.textContent = describe(job);
    // textContent не даёт выводу команды стать разметкой страницы
    output.textContent = job.output;
    if (isAtBottom) output.scrollTop = output.scrollHeight;
    stopButton.hidden = !job.is_running;
    forms.forEach(function (form) { form.querySelector("button").disabled = job.is_running; });
    clearTimeout(pollTimer);
    if (job.is_running) pollTimer = setTimeout(loadJob, POLL_INTERVAL_MS);
  }

  async function send(url, options) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok) {
      throw new Error(typeof data.detail === "string" ? data.detail : "Ошибка запроса");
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

  function showError(error) { statusLine.textContent = "Ошибка: " + error.message; }

  function loadJob() { send("/api/tools/job").then(showJob).catch(showError); }

  function readValues(form) {
    const values = {};
    form.querySelectorAll("[name]").forEach(function (field) {
      values[field.name] = field.type === "checkbox" ? field.checked : field.value;
    });
    return values;
  }

  forms.forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      const values = readValues(form);
      const needsConfirm = form.dataset.confirm && !values.dry_run;
      if (needsConfirm && !window.confirm(form.dataset.confirm)) return;
      post("/api/tools/run", { command: form.dataset.command, values: values })
        .then(function (job) { showJob(job); statusLine.scrollIntoView({ block: "center" }); })
        .catch(showError);
    });
  });
  stopButton.addEventListener("click", function () {
    post("/api/tools/stop", {}).then(showJob).catch(showError);
  });
  loadJob();
})();

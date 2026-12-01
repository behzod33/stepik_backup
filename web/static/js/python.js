// Редактор и запуск Python. Код выполняется в изолированном фрейме /sandbox/python без доступа к API сайта.
(function () {
  "use strict";
  const runner = document.getElementById("python-runner");
  if (!runner) return;
  const TIMEOUT_MS = 10000;
  const SAVE_DELAY_MS = 600;
  const INDENT = "    ";
  const stepId = document.getElementById("step").dataset.step;
  const code = document.getElementById("python-code");
  const status = document.getElementById("python-status");
  const output = document.getElementById("python-output");
  const stopButton = document.getElementById("python-stop");
  const startButtons = [document.getElementById("python-check"), document.getElementById("python-run")].filter(Boolean);
  let frame = null;
  let frameReady = null;
  let waiting = null;
  let nextId = 0;
  let isStopped = false;

  // ---- черновик -------------------------------------------------------------------
  let timer = null;
  function saveCode() {
    clearTimeout(timer);
    timer = null;
    return fetch("/api/code/" + stepId, {
      method: "PUT",
      keepalive: code.value.length < 15000,
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify({ text: code.value }),
    }).then(function (response) {
      if (!response.ok) throw new Error("not saved");
    }).catch(function () { showStatus("Код не сохранён: сайт не отвечает", "status-wrong"); });
  }
  function scheduleSave() {
    clearTimeout(timer);
    timer = setTimeout(saveCode, SAVE_DELAY_MS);
  }
  code.addEventListener("input", scheduleSave);
  window.addEventListener("pagehide", function () { if (timer) saveCode(); });

  // Tab добавляет отступ, но после Esc переводит фокус дальше: из редактора можно выйти с клавиатуры
  let canLeave = false;
  code.addEventListener("keydown", function (event) {
    if (event.key === "Escape") { canLeave = true; return; }
    if (event.key === "Tab" && !event.shiftKey && !canLeave) {
      event.preventDefault();
      code.setRangeText(INDENT, code.selectionStart, code.selectionEnd, "end");
      scheduleSave();
    }
    if (event.key !== "Shift") canLeave = false;
  });

  // ---- связь с фреймом --------------------------------------------------------------
  function openFrame() {
    if (frameReady) return frameReady;
    frame = document.createElement("iframe");
    frame.setAttribute("sandbox", "allow-scripts");
    frame.title = "Запуск Python";
    frame.hidden = true;
    frame.src = "/sandbox/python";
    frameReady = new Promise(function (resolve) { frame.onPythonReady = resolve; });
    document.body.append(frame);
    return frameReady;
  }
  window.addEventListener("message", function (event) {
    if (!frame || event.source !== frame.contentWindow) return;
    if (event.data.type === "frame-ready") frame.onPythonReady();
    if (event.data.type === "result" && waiting && event.data.id === waiting.id) {
      const resolve = waiting.resolve;
      waiting = null;
      resolve(event.data);
    }
  });
  async function runCode(input) {
    await openFrame();
    if (isStopped) return { output: "", error: "Остановлено" };
    return new Promise(function (resolve) {
      nextId += 1;
      waiting = { id: nextId, resolve: resolve };
      // у фрейма нет своего origin, поэтому адресата можно указать только как "*"; в сообщении только код и ввод
      frame.contentWindow.postMessage(
        { type: "run", id: nextId, code: code.value, input: input, timeout: TIMEOUT_MS }, "*");
    });
  }

  // ---- результаты: вывод программы вставляется только как текст ----------------------
  function showStatus(text, className) {
    status.textContent = text;
    status.className = className || "";
  }
  function addBlock(title, text, className) {
    const heading = document.createElement("h4");
    const pre = document.createElement("pre");
    heading.textContent = title;
    if (className) heading.className = className;
    pre.textContent = text || "(пусто)";
    output.append(heading, pre);
  }
  // Пробелы в конце строк и пустые строки в конце вывода не считаются ошибкой
  function normalize(text) {
    return text.replace(/\r\n/g, "\n").replace(/[ \t]+$/gm, "").replace(/\n+$/, "");
  }
  async function withRun(action) {
    isStopped = false;
    output.replaceChildren();
    startButtons.forEach(function (button) { button.disabled = true; });
    stopButton.hidden = false;
    showStatus("Выполняется… Первый запуск может занять несколько секунд");
    try {
      await action();
    } finally {
      startButtons.forEach(function (button) { button.disabled = false; });
      stopButton.hidden = true;
    }
  }
  function readSamples() {
    return Array.from(document.querySelectorAll("[data-sample]")).map(function (sample) {
      const blocks = sample.querySelectorAll("pre code");
      return { input: blocks[0].textContent, output: blocks[1].textContent };
    });
  }
  async function checkSamples() {
    const samples = readSamples();
    for (let i = 0; i < samples.length; i += 1) {
      const result = await runCode(samples[i].input);
      const isCorrect = !result.error && normalize(result.output) === normalize(samples[i].output);
      if (!isCorrect) {
        showStatus(isStopped ? "Остановлено" : "Пример " + (i + 1) + " не пройден", isStopped ? "" : "status-wrong");
        addBlock("Ввод", samples[i].input);
        addBlock("Ожидалось", samples[i].output);
        addBlock("Вывод программы", result.output);
        if (result.error) addBlock("Ошибка", result.error, "status-wrong");
        return;
      }
    }
    showStatus("Все примеры пройдены: " + samples.length + ". Если решение готово, отметьте шаг «Пройдено»", "status-correct");
  }
  async function runOnce() {
    const result = await runCode(document.getElementById("python-input").value);
    showStatus(isStopped ? "Остановлено" : (result.error ? "Программа завершилась с ошибкой" : "Готово"), result.error && !isStopped ? "status-wrong" : "");
    addBlock("Вывод программы", result.output);
    if (result.error) addBlock("Ошибка", result.error, "status-wrong");
  }

  const checkButton = document.getElementById("python-check");
  if (checkButton) checkButton.addEventListener("click", function () { withRun(checkSamples); });
  document.getElementById("python-run").addEventListener("click", function () { withRun(runOnce); });
  stopButton.addEventListener("click", function () {
    isStopped = true;
    if (frame) frame.contentWindow.postMessage({ type: "stop" }, "*");
  });
  document.getElementById("python-reset").addEventListener("click", function () {
    if (!window.confirm("Заменить ваш код исходным шаблоном?")) return;
    code.value = runner.dataset.template;
    saveCode();
  });
})();

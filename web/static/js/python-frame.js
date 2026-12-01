// Изолированный фрейм: запускает поток с Python и останавливает его по времени или кнопкой «Стоп».
(function () {
  "use strict";
  const site = new URL(document.currentScript.src).origin;
  let worker = null;
  let isReady = false;
  let task = null;
  let timer = null;

  function reply(message) { window.parent.postMessage(message, site); }
  function closeWorker() {
    clearTimeout(timer);
    if (worker) worker.terminate();
    worker = null;
    isReady = false;
  }
  function finish(result) {
    if (!task) return;
    const id = task.id;
    task = null;
    clearTimeout(timer);
    if (result.isBroken) closeWorker();
    reply({ type: "result", id: id, output: String(result.output || ""), error: String(result.error || "") });
  }
  function stop(error) {
    closeWorker();
    finish({ error: error });
  }
  function startTask() {
    timer = setTimeout(function () {
      stop("Превышено время выполнения: " + task.timeout / 1000 + " с");
    }, task.timeout);
    worker.postMessage({ id: task.id, code: task.code, input: task.input });
  }
  function createWorker() {
    // Chrome не запускает модульный поток из blob: во фрейме с пустым origin, поэтому поток обычный, а модуль
    // загружается через import(). С рабочим importScripts Pyodide не запускается, а здесь он не нужен
    const code = "self.importScripts = function () { throw new Error('importScripts выключен'); };" +
      "import(" + JSON.stringify(site + "/static/js/python-worker.js") + ")" +
      ".catch(function (error) { self.postMessage({ type: 'failed', error: String(error) }); });";
    const url = URL.createObjectURL(new Blob([code], { type: "text/javascript" }));
    worker = new Worker(url);
    worker.onmessage = function (event) {
      if (event.data.type === "ready") {
        isReady = true;
        if (task) startTask();
      } else if (event.data.type === "failed") {
        stop("Не удалось запустить Python: " + String(event.data.error).slice(0, 300));
      } else if (task && event.data.type === "result" && event.data.id === task.id) finish(event.data);
    };
    worker.onerror = function () { stop("Не удалось запустить Python. Обновите страницу"); };
  }

  window.addEventListener("message", function (event) {
    if (event.source !== window.parent || event.origin !== site) return;
    if (event.data.type === "stop") { stop("Остановлено"); return; }
    if (event.data.type !== "run" || task) return;
    task = event.data;
    if (!worker) createWorker();
    else if (isReady) startTask();
  });
  reply({ type: "frame-ready" });
})();

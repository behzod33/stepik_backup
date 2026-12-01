// Отметки курсов, цель на день, календарь и сертификат. Данные остаются на этом сайте.
(function () {
  "use strict";
  const SAVE_DELAY_MS = 600;
  const status = document.getElementById("marks-status");

  async function put(url, body) {
    const response = await fetch(url, {
      method: "PUT",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error("Не удалось сохранить");
    return response.json();
  }
  // Запросы идут по очереди: старое значение не сохранится позже нового
  let queue = Promise.resolve();
  function saveMarks(courseId, changes) {
    const request = queue.then(function () { return put("/api/courses/" + courseId + "/marks", changes); });
    queue = request.catch(function () { /* об ошибке сообщает тот, кто вызвал сохранение */ });
    return request.then(function (marks) {
      if (status) status.textContent = "Сохранено";
      return marks;
    }, function (error) {
      if (status) status.textContent = "Не удалось сохранить";
      throw error;
    });
  }

  document.querySelectorAll(".mark-btn").forEach(function (button) {
    button.addEventListener("click", function () {
      const mark = button.dataset.mark;
      const changes = {};
      changes[mark] = button.getAttribute("aria-pressed") !== "true";
      button.disabled = true;
      saveMarks(button.dataset.course, changes)
        .then(function (marks) {
          button.setAttribute("aria-pressed", String(marks[mark]));
          button.dispatchEvent(new CustomEvent("marks-saved", { bubbles: true, detail: marks }));
        })
        .catch(function () { /* сообщение уже показано */ })
        .finally(function () { button.disabled = false; });
    });
  });

  const notes = document.getElementById("course-notes");
  if (notes) {
    let timer = null;
    const courseId = notes.dataset.course;
    const save = function (changes) { saveMarks(courseId, changes).catch(function () { /* сообщение уже показано */ }); };
    const saveReview = function () {
      clearTimeout(timer);
      timer = null;
      save({ review: notes.elements.review.value });
    };
    notes.addEventListener("submit", function (event) { event.preventDefault(); });
    notes.addEventListener("change", function (event) {
      if (event.target.name === "rating") save({ rating: Number(event.target.value) });
      if (event.target.name === "deadline") save({ deadline: event.target.value || null });
      if (event.target.name === "review" && timer) saveReview();
    });
    notes.elements.review.addEventListener("input", function () {
      status.textContent = "…";
      clearTimeout(timer);
      timer = setTimeout(saveReview, SAVE_DELAY_MS);
    });
    document.getElementById("clear-rating").addEventListener("click", function () {
      notes.querySelectorAll("input[name=rating]").forEach(function (input) { input.checked = false; });
      save({ rating: 0 });
    });
  }

  const goalForm = document.getElementById("goal-form");
  if (goalForm) goalForm.addEventListener("submit", function (event) {
    event.preventDefault();
    const result = document.getElementById("goal-status");
    put("/api/settings/daily-goal", { steps: Number(goalForm.elements.steps.value) })
      .then(function (data) {
        const bar = document.getElementById("goal-bar");
        bar.style.width = Math.min(100, Number(bar.dataset.today) * 100 / data.steps) + "%";
        document.getElementById("goal-text").textContent = data.steps;
        result.textContent = "Сохранено";
      })
      .catch(function (error) { result.textContent = error.message; });
  });
  const calendar = document.getElementById("calendar");
  if (calendar) calendar.scrollLeft = calendar.scrollWidth;

  const owner = document.getElementById("certificate-name");
  if (owner) {
    owner.addEventListener("input", function () {
      document.getElementById("certificate-owner").textContent = owner.value.trim() || "Имя не указано";
    });
    document.getElementById("print-certificate").addEventListener("click", function () { window.print(); });
  }
})();

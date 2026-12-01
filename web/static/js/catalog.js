// Каталог: поиск, фильтры, сортировка, вид и выбор курсов. Фильтры хранятся в адресе страницы.
(function () {
  "use strict";
  const list = document.getElementById("catalog");
  if (!list) return;
  const form = document.getElementById("catalog-filters");
  const cards = Array.from(list.querySelectorAll(".catalog-card"));
  const fields = ["q", "group", "copy", "access", "sort"];
  const flags = ["favorite", "wish", "teaching"];
  // Что показывает каждый счётчик вверху
  const PRESETS = { all: {}, in_progress: { group: "in_progress" }, downloaded: { copy: "downloaded" }, update: { copy: "update" }, teaching: { teaching: "1" } };

  function normalize(text) { return text.toLowerCase().replace(/ё/g, "е"); }
  cards.forEach(function (card) { card.searchText = normalize(card.dataset.search); });

  // ---- фильтры ----------------------------------------------------------------------
  function readFilters() {
    const values = {};
    fields.forEach(function (name) { values[name] = form.elements[name].value.trim(); });
    flags.forEach(function (name) { values[name] = form.elements[name].checked ? "1" : ""; });
    return values;
  }
  function writeFilters(values) {
    fields.forEach(function (name) {
      const field = form.elements[name];
      field.value = values[name] || "";
      // неизвестное значение из адреса не выбирает ни одного варианта
      if (field.selectedIndex === -1) field.selectedIndex = 0;
    });
    flags.forEach(function (name) { form.elements[name].checked = values[name] === "1"; });
  }
  function matchesCopy(card, copy) {
    if (copy === "downloaded") return card.dataset.downloaded === "1";
    if (copy === "update") return card.dataset.update === "1";
    if (copy === "none") return card.dataset.downloaded === "0";
    return true;
  }
  function matches(card, values, words) {
    return words.every(function (word) { return card.searchText.includes(word); }) &&
      (!values.group || card.dataset.group === values.group) &&
      (!values.access || card.dataset.access === values.access) &&
      matchesCopy(card, values.copy) &&
      (!values.favorite || card.dataset.favorite === "1") &&
      (!values.wish || card.dataset.wish === "1") &&
      (!values.teaching || card.dataset.teaching === "1");
  }
  function compare(key) {
    const byOrder = function (a, b) { return a.dataset.order - b.dataset.order; };
    const number = function (card, name) { return Number(card.dataset[name]) || 0; };
    const sorts = {
      title: function (a, b) { return a.dataset.title.localeCompare(b.dataset.title, "ru"); },
      percent: function (a, b) { return number(b, "percent") - number(a, "percent"); },
      updated: function (a, b) { return b.dataset.updated.localeCompare(a.dataset.updated); },
      // число шагов 0 значит, что оно неизвестно, поэтому такие курсы в конце
      steps: function (a, b) { return (number(a, "steps") || Infinity) - (number(b, "steps") || Infinity) || 0; },
      size: function (a, b) { return number(b, "size") - number(a, "size"); },
    };
    return function (a, b) { return (sorts[key] ? sorts[key](a, b) : 0) || byOrder(a, b); };
  }
  function saveAddress(values) {
    const params = new URLSearchParams();
    Object.keys(values).forEach(function (name) { if (values[name]) params.set(name, values[name]); });
    const query = params.toString();
    history.replaceState(null, "", location.pathname + (query ? "?" + query : ""));
  }
  function isPreset(values, preset) {
    return Object.keys(values).every(function (name) {
      return name === "sort" || values[name] === (preset[name] || "");
    });
  }
  let sortedBy = "";
  function apply() {
    const values = readFilters();
    const words = normalize(values.q).split(/\s+/).filter(Boolean);
    if (values.sort !== sortedBy) {
      sortedBy = values.sort;
      list.append(...cards.slice().sort(compare(values.sort)));
    }
    let count = 0;
    cards.forEach(function (card) {
      const isVisible = matches(card, values, words);
      card.hidden = !isVisible;
      if (isVisible) count += 1;
    });
    document.getElementById("catalog-count").textContent = "Найдено курсов: " + count + " из " + cards.length;
    document.getElementById("catalog-empty").hidden = count > 0;
    document.getElementById("reset-filters").hidden = isPreset(values, {});
    document.querySelectorAll("[data-preset]").forEach(function (button) {
      button.setAttribute("aria-pressed", String(isPreset(values, PRESETS[button.dataset.preset])));
    });
    saveAddress(values);
    showSelection();
  }
  function usePreset(preset) {
    writeFilters(Object.assign({ sort: form.elements.sort.value }, preset));
    apply();
  }

  // ---- выбор курсов -------------------------------------------------------------------
  const bar = document.getElementById("selection-bar");
  function showSelection() {
    if (!bar) return;
    const selected = cards.filter(function (card) { return card.querySelector(".select-course").checked; });
    const hidden = selected.filter(function (card) { return card.hidden; }).length;
    cards.forEach(function (card) { card.classList.toggle("is-selected", selected.includes(card)); });
    bar.hidden = selected.length === 0;
    document.body.classList.toggle("has-selection", selected.length > 0);
    // выбранные курсы могут скрыться после смены фильтра, но всё равно попадут в форму
    document.getElementById("selection-count").textContent =
      "Выбрано: " + selected.length + (hidden ? " (скрыто фильтрами: " + hidden + ")" : "");
    const ids = selected.map(function (card) { return card.dataset.id; }).join(",");
    document.getElementById("download-selected").href = "/tools?command=backup&ids=" + ids;
  }
  if (bar) {
    list.addEventListener("change", function (event) {
      if (event.target.classList.contains("select-course")) showSelection();
    });
    document.getElementById("select-visible").addEventListener("click", function () {
      cards.forEach(function (card) { if (!card.hidden) card.querySelector(".select-course").checked = true; });
      showSelection();
    });
    document.getElementById("clear-selection").addEventListener("click", function () {
      cards.forEach(function (card) { card.querySelector(".select-course").checked = false; });
      showSelection();
    });
  }

  // ---- вид ----------------------------------------------------------------------------
  function setView(view) {
    list.dataset.view = view;
    document.querySelectorAll("button[data-view]").forEach(function (button) {
      button.setAttribute("aria-pressed", String(button.dataset.view === view));
    });
  }
  document.querySelectorAll("button[data-view]").forEach(function (button) {
    button.addEventListener("click", function () {
      setView(button.dataset.view);
      try { localStorage.setItem("catalogView", button.dataset.view); } catch (e) { /* вид не запоминается */ }
    });
  });
  try { setView(localStorage.getItem("catalogView") === "list" ? "list" : "cards"); } catch (e) { setView("cards"); }

  form.addEventListener("submit", function (event) { event.preventDefault(); });
  form.addEventListener("input", apply);
  document.querySelectorAll("[data-preset]").forEach(function (button) {
    button.addEventListener("click", function () { usePreset(PRESETS[button.dataset.preset]); });
  });
  ["reset-filters", "reset-empty"].forEach(function (id) {
    document.getElementById(id).addEventListener("click", function () {
      usePreset({});
      form.elements.q.focus();
    });
  });
  list.addEventListener("marks-saved", function (event) {
    const card = event.target.closest(".catalog-card");
    card.dataset.wish = event.detail.is_wishlist ? "1" : "0";
    apply();
  });
  writeFilters(Object.fromEntries(new URLSearchParams(location.search)));
  apply();
})();

/* Оболочка интерфейса редактора макеток: тема, панели (скрыть/растянуть), сворачиваемые
   разделы, масштаб, сетка холста, справка и горячие клавиши, значки в палитре деталей.
   Логика редактора — в app.js; здесь только оформление поверх неё. Подключается после
   app.js и оборачивает несколько его функций (applyView, renderTop, setTool,
   renderInspector), не меняя их поведения. */
"use strict";
(() => {
  const $ = (s) => document.querySelector(s);
  const store = {
    get(k, d) { try { const v = localStorage.getItem("bb.ui." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("bb.ui." + k, JSON.stringify(v)); } catch { /* приватный режим */ } },
  };
  const root = document.documentElement, body = document.body;
  const wrap = (name, after) => {
    const orig = window[name];
    if (typeof orig !== "function") return;
    window[name] = function (...a) { const r = orig.apply(this, a); try { after(...a); } catch (e) { console.warn("ui.js:", name, e); } return r; };
  };

  // ---------------------------------------------------------------- тема
  function setTheme(t) {
    root.dataset.theme = t; store.set("theme", t);
    $("#btnTheme").innerHTML = t === "dark"
      ? '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>'
      : '<svg viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1111.2 3a7 7 0 009.8 9.8z"/></svg>';
    window.dispatchEvent(new CustomEvent("bb:theme", { detail: { theme: t } }));
  }
  const toggleTheme = () => setTheme(root.dataset.theme === "dark" ? "light" : "dark");
  setTheme(store.get("theme", root.dataset.theme || "light"));
  $("#btnTheme").onclick = toggleTheme;

  // ---------------------------------------------------------------- панели
  const W = { left: [180, 520, 270], right: [240, 640, 340] };
  for (const side of ["left", "right"]) {
    const w = store.get(side + "W", W[side][2]);
    body.style.setProperty(`--${side}-w`, w + "px");
    body.classList.toggle("no-" + side, !!store.get(side + "Hidden", false));
  }
  function togglePanel(side) {
    const hidden = body.classList.toggle("no-" + side);
    store.set(side + "Hidden", hidden);
  }
  $("#btnToggleLeft").onclick = () => togglePanel("left");
  $("#btnToggleRight").onclick = () => togglePanel("right");
  for (const [id, side] of [["#resizeLeft", "left"], ["#resizeRight", "right"]]) {
    const h = $(id);
    h.addEventListener("mousedown", (e) => {
      e.preventDefault();
      const x0 = e.clientX, w0 = parseFloat(getComputedStyle(body).getPropertyValue(`--${side}-w`)) || W[side][2];
      body.classList.add("resizing"); h.classList.add("active");
      const move = (ev) => {
        const dx = side === "left" ? ev.clientX - x0 : x0 - ev.clientX;
        const w = Math.round(Math.min(W[side][1], Math.max(W[side][0], w0 + dx)));
        body.style.setProperty(`--${side}-w`, w + "px");
      };
      const up = () => {
        window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
        body.classList.remove("resizing"); h.classList.remove("active");
        store.set(side + "W", parseFloat(body.style.getPropertyValue(`--${side}-w`)));
      };
      window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
    });
    h.addEventListener("dblclick", () => { body.style.setProperty(`--${side}-w`, W[side][2] + "px"); store.set(side + "W", W[side][2]); });
  }

  // сворачиваемые разделы слева
  const folds = store.get("folds", {});
  document.querySelectorAll(".fold").forEach((s) => {
    const k = s.dataset.fold;
    s.classList.toggle("collapsed", !!folds[k]);
    s.querySelector(":scope > h3").addEventListener("click", () => {
      folds[k] = s.classList.toggle("collapsed"); store.set("folds", folds);
    });
  });

  // ---------------------------------------------------------------- масштаб и сетка
  const pct = $("#zoomPct"), cw = $("#canvasWrap");
  function syncView() {
    if (typeof view === "undefined") return;
    pct.textContent = Math.round(view.s * 100) + "%";
    const g = 22 * Math.max(0.5, Math.min(2.5, view.s));  // сетка «едет» вместе с холстом
    cw.style.backgroundSize = `${g}px ${g}px`;
    cw.style.backgroundPosition = `${view.tx}px ${view.ty}px`;
  }
  wrap("applyView", syncView);
  function zoomBy(f, cx, cy) {
    if (typeof view === "undefined") return;
    const r = cw.getBoundingClientRect();
    const mx = cx ?? r.width / 2, my = cy ?? r.height / 2;
    const s2 = Math.min(6, Math.max(0.1, view.s * f));
    view.tx = mx - (mx - view.tx) * (s2 / view.s); view.ty = my - (my - view.ty) * (s2 / view.s); view.s = s2;
    applyView();
  }
  const zoomTo = (s) => zoomBy(s / view.s);
  $("#btnZoomIn").onclick = () => zoomBy(1.25);
  $("#btnZoomOut").onclick = () => zoomBy(1 / 1.25);
  pct.onclick = () => zoomTo(1);
  syncView();

  // ---------------------------------------------------------------- верхняя панель
  const MODE = { schematic: "схема", board: "макетка" };
  function syncTop() {
    const t = $("#docTitle"), txt = t.textContent;
    const m = txt.match(/^(Схема|Макетка):\s*(.*?)\s+·\s+(.*)$/);
    if (m) {
      t.replaceChildren(document.createTextNode(m[2]), Object.assign(document.createElement("span"), { className: "path", textContent: m[3] }));
      t.title = `${m[2]} · ${m[3]}`;
    } else t.title = txt;
    const mode = body.dataset.mode;
    $("#modeChip").textContent = st.schematic || mode === "board" ? MODE[mode] || "" : "";
    const save = $("#btnSave");
    save.classList.toggle("clean", !(st.dirty && st.dirty.size));
    save.disabled = !st.schematic && mode !== "board";
  }
  wrap("renderTop", syncTop);

  // ---------------------------------------------------------------- инструмент и подсказка
  const TOOL = { select: "выбор", place: "установка детали", port: "новый выход", connect: "соединение выходов" };
  function syncTool(t) {
    const s = $("#statusTool");
    s.dataset.tool = t?.type || "select";
    s.textContent = TOOL[t?.type] || t?.type || "";
    markPalette();
    const h = $("#hint");  // «Esc» в подсказке — как клавиша
    if (h.textContent.includes("Esc")) h.innerHTML = h.textContent.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])).replace(/Esc/g, "<kbd>Esc</kbd>");
  }
  wrap("setTool", syncTool);

  // ---------------------------------------------------------------- значки в палитре деталей
  const ICONS = {
    wire: '<path d="M3 17c4 0 4-10 9-10s5 10 9 10"/>',
    resistor: '<path d="M2 12h4l1.5-4 3 8 3-8 3 8 1.5-4h4"/>',
    capacitor: '<path d="M2 12h8M14 12h8M10 5v14M14 5v14"/>',
    diode: '<path d="M2 12h20M8 6v12l9-6-9-6zM17 6v12"/>',
    led: '<path d="M2 14h20M7 9v10l8-5-8-5zM15 9v10M16 6l3-3M19 7l3-3"/>',
    pot: '<path d="M2 14h4l1.5-4 3 8 3-8 3 8 1.5-4h4M12 3v6M9 6l3 3 3-3"/>',
    transistor: '<circle cx="13" cy="12" r="8"/><path d="M2 12h7M9 7v10M9 10l7-5M9 14l7 5"/>',
    dip: '<rect x="6" y="3" width="12" height="18" rx="1.5"/><path d="M3 7h3M3 12h3M3 17h3M18 7h3M18 12h3M18 17h3"/>',
    source: '<path d="M2 12h7M15 12h7M9 6v12M15 9v6"/><path d="M5 4v4M3 6h4"/>',
    esp32: '<rect x="4" y="3" width="16" height="18" rx="2"/><rect x="8" y="7" width="8" height="7" rx="1"/><path d="M8 18h8"/>',
    tag: '<path d="M3 7a2 2 0 012-2h9l6 7-6 7H5a2 2 0 01-2-2z"/><circle cx="8" cy="12" r="1.3" class="fill"/>',
  };
  function syncInspector() {
    const pal = document.querySelector("#inspector .palette");
    if (!pal || typeof LIB === "undefined") return;
    const byTitle = Object.fromEntries(Object.entries(LIB.kinds || {}).map(([k, v]) => [v.title, k]));
    pal.querySelectorAll("button").forEach((b) => {
      if (b.querySelector(".kico")) return;
      const k = byTitle[b.textContent.trim()];
      if (!k || !ICONS[k]) return;
      b.dataset.kind = k;
      b.insertAdjacentHTML("afterbegin", `<svg class="kico" viewBox="0 0 24 24">${ICONS[k]}</svg>`);
    });
  }
  function markPalette() {
    const k = typeof tool !== "undefined" && tool.type === "place" ? tool.kind : null;
    document.querySelectorAll("#inspector .palette button").forEach((b) => b.classList.toggle("on", !!k && b.dataset.kind === k));
  }
  wrap("renderInspector", () => { syncInspector(); markPalette(); });

  // ---------------------------------------------------------------- справка
  const help = $("#helpBox");
  const showHelp = (on = help.hidden) => { help.hidden = !on; };
  $("#btnHelp").onclick = () => showHelp(true);
  help.addEventListener("click", (e) => { if (e.target === help || e.target.closest("[data-close]")) showHelp(false); });
  document.addEventListener("click", (e) => {  // отчёт проверки закрывается кликом мимо
    const rb = $("#reportBox");
    if (!rb.hidden && !e.target.closest("#reportBox, #statusReport")) rb.hidden = true;
  });

  // ---------------------------------------------------------------- клавиши
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !help.hidden) { showHelp(false); e.stopImmediatePropagation(); return; }
    if (e.key === "Escape") $("#reportBox").hidden = true;
    const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key;
    if (k === "?" ) { e.preventDefault(); showHelp(); }
    else if (k === "f" || k === "F" || k === "а" || k === "А") { e.preventDefault(); fit(); }
    else if (k === "+" || k === "=") { e.preventDefault(); zoomBy(1.25); }
    else if (k === "-" || k === "_") { e.preventDefault(); zoomBy(1 / 1.25); }
    else if (k === "0") { e.preventDefault(); zoomTo(1); }
    else if (k === "[" || k === "х") { e.preventDefault(); togglePanel("left"); }
    else if (k === "]" || k === "ъ") { e.preventDefault(); togglePanel("right"); }
    else if (k === "t" || k === "T" || k === "е" || k === "Е") { e.preventDefault(); toggleTheme(); }
    else if ((k === "c" || k === "C" || k === "с" || k === "С") && body.dataset.mode === "schematic" && st.schematic) { e.preventDefault(); $("#btnConnect").click(); }
  }, true);

  // первая синхронизация (app.js уже мог всё отрисовать)
  syncTop(); syncTool(typeof tool !== "undefined" ? tool : null); syncInspector();
})();

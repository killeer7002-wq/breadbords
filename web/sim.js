/* Физическая симуляция в редакторе макеток: запуск, графики по клику, параметры деталей, виртуальный стенд.
   Работает поверх app.js через window.bb (состояние) и событие "bb:select"; сервер — /api/sim/* (bbkit/sim/api.py).
   Все классы — с префиксом sim-, стили — web/sim.css. */
"use strict";
(function () {
  const $ = (s, r = document) => r.querySelector(s);
  const h = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k.nodeType ? k : String(k));
    return e;
  };
  async function api(path, body) {
    const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    const r = await fetch(path, opt);
    const data = (r.headers.get("Content-Type") || "").includes("json") ? await r.json() : await r.text();
    if (!r.ok) throw new Error(data.error || data);
    return data;
  }
  const css = (name, fb) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fb;
  const COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf", "#8c564b", "#e377c2"];

  // ------------------------------------------------------------------ состояние
  const S = {
    open: false, tab: "plots", busy: false,
    opts: JSON.parse(localStorage.getItem("sim.opts") || "null") || { t_ms: 5, spectrum: false, colorNets: true, autoRun: false },
    dac: JSON.parse(localStorage.getItem("sim.dac") || "{}"),
    probes: JSON.parse(localStorage.getItem("sim.probes") || "[]"),
    info: null, traces: [], schema: null, selPart: null, view: null, stand: null, standTimer: null, inst: "",
    error: "",
  };
  const persist = () => {
    localStorage.setItem("sim.opts", JSON.stringify(S.opts));
    localStorage.setItem("sim.dac", JSON.stringify(S.dac));
    localStorage.setItem("sim.probes", JSON.stringify(S.probes));
  };
  const bb = () => window.bb && window.bb.st;

  function requestBody() {
    const st = bb();
    if (!st) return {};
    if (st.schematic) return { schematic: st.schematic, boards: st.boards };
    return { board: st.boards[st.ref] };
  }
  // экземпляры, в которые входит открытая макетка (для режима «одна макетка»)
  function instancesOfRef() {
    const st = bb();
    if (!st || !st.schematic || !st.ref) return [];
    return st.schematic.instances.filter((i) => i.board === st.ref).map((i) => i.id);
  }
  function currentInst() {
    const st = bb();
    if (!st) return "";
    if (st.mode !== "board") return "";
    const list = instancesOfRef();
    if (!st.schematic) return st.boards[st.ref]?.id || "";
    if (!list.includes(S.inst)) S.inst = list[0] || "";
    return S.inst;
  }
  function boardIdForSingle() { const st = bb(); return st && !st.schematic && st.ref ? st.boards[st.ref]?.id : null; }

  // ------------------------------------------------------------------ интерфейс
  let root, dock, body;
  function build() {
    root = $("#sim-root") || document.body.appendChild(h("div", { id: "sim-root" }));
    const toggle = h("button", { class: "sim-toggle", title: "Физическая симуляция схемы: графики, параметры деталей, виртуальный стенд", onclick: () => setOpen(!S.open) }, "⚡ Симуляция");
    const end = $(".tb-group.tb-end"), help = $("#btnHelp");
    if (end) end.insertBefore(toggle, help && help.parentNode === end ? help : null);
    else if ($("#top")) $("#top").append(toggle);
    else { toggle.classList.add("sim-floating"); root.append(toggle); }
    dock = h("section", { class: "sim-dock", hidden: true });
    const grip = h("div", { class: "sim-grip", title: "Потяните, чтобы изменить высоту" });
    grip.addEventListener("mousedown", (e) => {
      e.preventDefault();
      const y0 = e.clientY, h0 = dock.offsetHeight;
      const mv = (ev) => { dock.style.height = Math.max(160, Math.min(window.innerHeight - 120, h0 - (ev.clientY - y0))) + "px"; syncZoomBar(); drawAll(); };
      const up = () => { window.removeEventListener("mousemove", mv); window.removeEventListener("mouseup", up); };
      window.addEventListener("mousemove", mv); window.addEventListener("mouseup", up);
    });
    body = h("div", { class: "sim-body" });
    dock.append(grip, h("div", { class: "sim-tabs" }), body);
    ($("#canvasWrap") || root).append(dock);
    // панель лежит внутри холста: колесо и перетаскивание в ней — свои (прокрутка, выделение текста),
    // а не масштаб и сдвиг схемы
    for (const ev of ["wheel", "mousedown", "dblclick"]) dock.addEventListener(ev, (e) => e.stopPropagation());
    window.addEventListener("bb:select", (e) => onSelect(e.detail));
    document.addEventListener("click", onCanvasClick, true);
    new MutationObserver(() => colorNets()).observe($("#canvas") || document.body, { childList: true, subtree: false });
    window.addEventListener("resize", drawAll);
    window.addEventListener("bb:theme", () => redrawPlots());
  }
  function setOpen(v) {
    S.open = v; dock.hidden = !v;
    document.body.classList.toggle("sim-open", v);
    $(".sim-toggle")?.classList.toggle("on", v);
    syncZoomBar();
    if (v) render(); else { stopStandPoll(); stopTermPoll(); colorNets(); }
  }
  function syncZoomBar() {
    const z = $("#zoomBar");
    if (z) z.style.bottom = S.open ? dock.offsetHeight + 10 + "px" : "";
  }
  function setTab(t) { S.tab = t; render(); }
  function render() {
    if (!S.open) return;
    const tabs = $(".sim-tabs", dock);
    tabs.replaceChildren(
      ...[["plots", "Графики"], ["params", "Параметры"], ["stand", "Виртуальный стенд"], ["term", "Терминал"], ["compare", "Сравнение"]].map(([k, t]) =>
        h("button", { class: "sim-tab" + (S.tab === k ? " on" : ""), onclick: () => setTab(k) }, t)),
      h("span", { class: "sim-status" + (S.error ? " sim-err" : "") }, S.busy ? "считаю…" : S.error || summaryLine()),
      h("button", { class: "sim-close", title: "Закрыть", onclick: () => setOpen(false) }, "×"));
    if (S.tab === "plots") renderPlots();
    else if (S.tab === "params") renderParams();
    else if (S.tab === "term") renderTerm();
    else if (S.tab === "compare") renderCompare();
    else renderStand();
    if (S.tab !== "term") stopTermPoll();
  }
  function summaryLine() {
    if (!S.info) return "Нажмите ▶, затем кликайте по выходам, отверстиям и деталям — их сигналы появятся здесь.";
    const i = S.info;
    return `${((i.t1 - i.t0) * 1e3).toFixed(2)} мс · шаг ${(i.dt * 1e6).toFixed(2)} мкс · ${i.nodes} узлов` +
      (i.warnings?.length ? ` · ⚠ ${i.warnings.length}` : "");
  }

  // ------------------------------------------------------------------ вкладка «Графики»
  function espList() {
    if (S.info?.esp?.length) return S.info.esp.map((e) => e.key);
    const st = bb(); const out = [];
    if (!st) return out;
    const insts = st.schematic ? st.schematic.instances : [{ id: st.boards[st.ref]?.id, board: st.ref }];
    for (const i of insts) {
      for (const p of partsOf(i)) if (p.kind === "esp32") out.push(`${i.id}/${p.id}`);
    }
    return out;
  }
  function dacInputs() {
    const out = [];
    for (const key of espList()) {
      S.dac[key] = S.dac[key] || { IO25: 126, IO26: 126 };
      for (const pin of ["IO25", "IO26"]) {
        const inp = h("input", { type: "number", min: 0, max: 255, value: S.dac[key][pin], class: "sim-num", title: `Код ЦАП ${key}.${pin} (0…255)` });
        inp.addEventListener("change", () => { S.dac[key][pin] = +inp.value; persist(); if (S.opts.autoRun) run(); });
        out.push(h("label", { class: "sim-field" }, `${key.split("/")[0]}.${pin}`, inp));
      }
    }
    return out;
  }
  function renderPlots() {
    const tIn = h("input", { type: "number", min: 0.01, step: "any", value: S.opts.t_ms, class: "sim-num" });
    tIn.addEventListener("change", () => { S.opts.t_ms = +tIn.value; persist(); });
    const chk = (key, label, title) => {
      const c = h("input", { type: "checkbox" }); c.checked = !!S.opts[key];
      c.addEventListener("change", () => { S.opts[key] = c.checked; persist(); if (key === "spectrum") loadTraces(); if (key === "colorNets") colorNets(); });
      return h("label", { class: "sim-field", title }, c, label);
    };
    const instSel = (() => {
      const list = instancesOfRef();
      if (bb()?.mode !== "board" || list.length < 2) return null;
      const s = h("select", { title: "Клики по макетке относятся к этому экземпляру" }, ...list.map((x) => h("option", { value: x }, x)));
      s.value = currentInst(); s.addEventListener("change", () => (S.inst = s.value));
      return h("label", { class: "sim-field" }, "экземпляр", s);
    })();
    const bar = h("div", { class: "sim-bar" },
      h("button", { class: "sim-run", disabled: S.busy, onclick: run, title: "Запустить симуляцию (рабочая точка + переходный процесс с шумом)" }, "▶ Запустить"),
      h("label", { class: "sim-field" }, "время, мс", tIn),
      ...dacInputs(), instSel,
      chk("spectrum", "спектр", "Показывать спектральную плотность вместо осциллограммы"),
      chk("colorNets", "цвет цепей", "Раскрасить отверстия схемы по среднему напряжению"),
      chk("autoRun", "авто", "Перезапускать при изменении кодов ЦАП и параметров"),
      h("span", { class: "sim-spacer" }),
      S.probes.length ? h("button", { onclick: () => { S.probes = []; S.traces = []; persist(); render(); } }, "убрать все") : null);
    const chips = h("div", { class: "sim-chips" }, S.probes.length ? S.probes.map((p, i) =>
      h("span", { class: "sim-chip", style: `border-color:${COLORS[i % COLORS.length]}` }, probeLabel(p),
        h("button", { title: "Убрать", onclick: () => { S.probes.splice(i, 1); persist(); loadTraces(); } }, "×")))
      : h("span", { class: "sim-hint" }, "Щупов нет: кликните выход (плашку), отверстие или деталь на схеме."));
    const warn = S.info?.warnings?.length ? h("details", { class: "sim-warn" }, h("summary", {}, `Не моделируется: ${S.info.warnings.length}`),
      h("ul", {}, S.info.warnings.map((w) => h("li", {}, w)))) : null;
    const plots = h("div", { class: "sim-plots" });
    body.replaceChildren(...[bar, chips, warn, plots].filter(Boolean));
    drawAll();
  }
  function probeLabel(p) {
    return p.part ? `деталь ${p.part}` : p.port ? `выход ${p.port}` : p.hole ? `отверстие ${p.hole}` : `цепь ${p.net}`;
  }
  function addProbe(p) {
    const k = JSON.stringify(p);
    if (S.probes.some((x) => JSON.stringify(x) === k)) return;
    S.probes.push(p); persist();
    if (S.tab !== "plots") S.tab = "plots";
    if (S.info) loadTraces(); else render();
  }

  async function run() {
    if (S.busy) return;
    S.busy = true; S.error = ""; render();
    try {
      const st = bb();
      const req = { ...requestBody(), t_ms: S.opts.t_ms, dac: S.dac };
      if (!st || (!st.schematic && !st.ref)) throw new Error("откройте схему или макетку");
      S.info = await api("/api/sim/run", req);
      await loadTraces(false);
      colorNets();
    } catch (e) { S.error = "Ошибка: " + e.message; }
    S.busy = false; render();
  }
  async function loadTraces(rerender = true) {
    if (!S.info || !S.probes.length) { S.traces = []; if (rerender) render(); return; }
    try {
      const r = await api("/api/sim/probe", { items: S.probes, max_points: 1600, spectrum: S.opts.spectrum });
      S.traces = r.traces; S.view = null;
    } catch (e) { S.error = "Ошибка: " + e.message; }
    if (rerender) render();
  }

  // ------------------------------------------------------------------ рисование графиков
  const fmt = (v, unit) => {
    if (v === null || v === undefined || !isFinite(v)) return "—";
    if (unit === "лог") return String(Math.round(v * 1000) / 1000);
    const a = Math.abs(v);
    const pre = [[1e6, "М"], [1e3, "к"], [1, ""], [1e-3, "м"], [1e-6, "мк"], [1e-9, "н"], [1e-12, "п"]];
    if (a === 0) return "0 " + unit;
    for (const [k, p] of pre) if (a >= k * 0.9995) return (v / k).toPrecision(4).replace(/\.?0+$/, "") + " " + p + unit;
    return v.toExponential(2) + " " + unit;
  };
  function groups() {   // одинаковые единицы одной детали — на один график
    const g = [];
    for (const [i, tr] of S.traces.entries()) {
      const base = tr.id.split(":")[0] + "|" + tr.unit;
      let grp = tr.unit === "лог" || S.opts.spectrum ? null : g.find((x) => x.key === base && x.items.length < 4);
      if (!grp) { grp = { key: base, items: [] }; g.push(grp); }
      grp.items.push({ tr, color: COLORS[i % COLORS.length] });
    }
    return g;
  }
  function drawAll() {
    const box = $(".sim-plots", dock);
    if (!box || S.tab !== "plots") return;
    box.replaceChildren();
    if (!S.traces.length) return;
    for (const g of groups()) {
      const cv = h("canvas", { class: "sim-plot" + (g.items[0].tr.unit === "лог" && !S.opts.spectrum ? " sim-digital" : "") });
      const legend = h("div", { class: "sim-legend" }, g.items.map(({ tr, color }) => {
        const s = tr.stats;
        const extra = tr.unit === "лог" ? ` · P(1)=${s.p1.toFixed(3)} · фронтов ${s.edges}${s.tau_us ? ` · τ≈${s.tau_us.toFixed(1)} мкс` : ""}`
          : ` · ср ${fmt(s.mean, tr.unit)} · σ ${fmt(s.std, tr.unit)} · ${fmt(s.min, tr.unit)} … ${fmt(s.max, tr.unit)}`;
        return h("span", { class: "sim-leg" }, h("i", { style: `background:${color}` }), tr.title, h("small", {}, extra));
      }));
      const wrap = h("div", { class: "sim-plotwrap" }, legend, cv);
      box.append(wrap);
      setupPlot(cv, g);
    }
  }
  function setupPlot(cv, g) {
    const spec = S.opts.spectrum;
    const draw = (hoverX) => {
      const dpr = window.devicePixelRatio || 1;
      const W = cv.clientWidth, H = cv.clientHeight;
      cv.width = W * dpr; cv.height = H * dpr;
      const c = cv.getContext("2d"); c.setTransform(dpr, 0, 0, dpr, 0, 0);
      c.clearRect(0, 0, W, H);
      const L = 64, R = 10, T = 6, B = 18, pw = W - L - R, ph = H - T - B;
      const series = g.items.map(({ tr, color }) => {
        if (spec) return tr.psd ? { x: tr.psd.f, y: tr.psd.p.map((p) => Math.sqrt(p)), color, tr } : null;
        return { x: tr.t, y: tr.y, lo: tr.ymin, hi: tr.ymax, color, tr };
      }).filter(Boolean);
      if (!series.length) { c.fillStyle = "#888"; c.fillText("нет спектра для логического сигнала", L, T + 14); return; }
      let x0 = Math.min(...series.map((s) => s.x[0])), x1 = Math.max(...series.map((s) => s.x[s.x.length - 1]));
      if (!spec && S.view) [x0, x1] = S.view;
      const tx = spec ? (x) => L + (Math.log10(x) - Math.log10(x0)) / (Math.log10(x1) - Math.log10(x0)) * pw : (x) => L + (x - x0) / (x1 - x0 || 1) * pw;
      let y0 = Infinity, y1 = -Infinity;
      for (const s of series) for (let i = 0; i < s.x.length; i++) {
        if (s.x[i] < x0 || s.x[i] > x1) continue;
        const a = s.lo ? s.lo[i] : s.y[i], b = s.hi ? s.hi[i] : s.y[i];
        if (spec && !(a > 0)) continue;
        y0 = Math.min(y0, a); y1 = Math.max(y1, b);
      }
      if (!isFinite(y0)) { y0 = 0; y1 = 1; }
      if (g.items[0].tr.unit === "лог" && !spec) { y0 = -0.1; y1 = 1.1; }
      if (spec) { y0 = Math.log10(y0); y1 = Math.log10(y1); }
      if (y1 - y0 < 1e-12) { y0 -= 0.5; y1 += 0.5; }
      const pad = (y1 - y0) * 0.06; y0 -= pad; y1 += pad;
      const ty = spec ? (y) => T + (1 - (Math.log10(y) - y0) / (y1 - y0)) * ph : (y) => T + (1 - (y - y0) / (y1 - y0)) * ph;
      // сетка и подписи
      c.font = "11px " + css("--font-mono", "monospace"); c.strokeStyle = css("--border", "#d8dde5"); c.fillStyle = css("--muted", "#5a6475"); c.lineWidth = 1;
      const unit = spec ? "В/√Гц" : g.items[0].tr.unit;
      const ticks = unit === "лог" && !spec ? [0, 1].map((v) => [v, ty(v)])
        : [0, 1, 2, 3, 4].map((k) => [y0 + (y1 - y0) * k / 4, T + (1 - k / 4) * ph]);
      for (const [yv, yy] of ticks) {
        c.beginPath(); c.moveTo(L, yy); c.lineTo(L + pw, yy); c.stroke();
        c.fillText(unit === "лог" && !spec ? String(yv) : spec ? fmt(10 ** yv, unit) : fmt(yv, unit), 2, yy + 4);
      }
      for (let k = 0; k <= 6; k++) {
        const xv = spec ? 10 ** (Math.log10(x0) + (Math.log10(x1) - Math.log10(x0)) * k / 6) : x0 + (x1 - x0) * k / 6;
        const xx = L + pw * k / 6;
        c.beginPath(); c.moveTo(xx, T); c.lineTo(xx, T + ph); c.stroke();
        c.fillText(spec ? fmt(xv, "Гц") : fmt(xv, "с"), Math.min(xx - 16, W - 60), H - 4);
      }
      // кривые
      c.save(); c.beginPath(); c.rect(L, T, pw, ph); c.clip();
      for (const s of series) {
        if (s.lo && !spec) {
          c.fillStyle = s.color + "33"; c.beginPath();
          let first = true;
          for (let i = 0; i < s.x.length; i++) { const X = tx(s.x[i]), Y = ty(s.hi[i]); first ? c.moveTo(X, Y) : c.lineTo(X, Y); first = false; }
          for (let i = s.x.length - 1; i >= 0; i--) c.lineTo(tx(s.x[i]), ty(s.lo[i]));
          c.fill();
        }
        c.strokeStyle = s.color; c.lineWidth = 1.2; c.beginPath();
        const step = s.tr.unit === "лог" && !spec;
        for (let i = 0; i < s.x.length; i++) {
          const X = tx(s.x[i]), Y = ty(spec ? Math.max(s.y[i], 1e-30) : s.y[i]);
          if (i === 0) c.moveTo(X, Y); else if (step) { c.lineTo(X, ty(s.y[i - 1])); c.lineTo(X, Y); } else c.lineTo(X, Y);
        }
        c.stroke();
      }
      // перекрестие
      if (hoverX !== undefined && hoverX >= L && hoverX <= L + pw) {
        c.strokeStyle = css("--muted", "#555"); c.setLineDash([3, 3]); c.beginPath(); c.moveTo(hoverX, T); c.lineTo(hoverX, T + ph); c.stroke(); c.setLineDash([]);
        const xv = spec ? 10 ** (Math.log10(x0) + (hoverX - L) / pw * (Math.log10(x1) - Math.log10(x0))) : x0 + (hoverX - L) / pw * (x1 - x0);
        let txt = spec ? fmt(xv, "Гц") : fmt(xv, "с");
        for (const s of series) {
          let lo = 0, hi = s.x.length - 1;
          while (hi - lo > 1) { const m = (lo + hi) >> 1; if (s.x[m] < xv) lo = m; else hi = m; }
          txt += "   " + fmt(s.y[lo], spec ? "В/√Гц" : s.tr.unit);
        }
        c.restore();
        c.fillStyle = css("--panel", "#fff"); const w = c.measureText(txt).width + 8;
        const bx = Math.min(hoverX + 6, W - w - 2);
        c.fillRect(bx, T, w, 15); c.fillStyle = css("--fg", "#1f2430"); c.fillText(txt, bx + 4, T + 11);
        return;
      }
      c.restore();
      cv._map = { L, pw, x0, x1 };
    };
    draw();
    cv.addEventListener("mousemove", (e) => { const r = cv.getBoundingClientRect(); drawSiblings(e.clientX - r.left); });
    cv.addEventListener("mouseleave", () => drawSiblings(undefined));
    cv._draw = draw;
    if (spec) return;
    cv.addEventListener("wheel", (e) => {
      e.preventDefault();
      const m = cv._map; if (!m) return;
      const r = cv.getBoundingClientRect();
      const xv = m.x0 + (e.clientX - r.left - m.L) / m.pw * (m.x1 - m.x0);
      const k = e.deltaY > 0 ? 1.25 : 0.8;
      S.view = [xv - (xv - m.x0) * k, xv + (m.x1 - xv) * k];
      redrawPlots();
    }, { passive: false });
    let drag = null;
    cv.addEventListener("mousedown", (e) => { drag = { x: e.clientX, v: [cv._map.x0, cv._map.x1] }; });
    window.addEventListener("mouseup", () => (drag = null));
    cv.addEventListener("mousemove", (e) => {
      if (!drag) return;
      const m = cv._map, dx = (e.clientX - drag.x) / m.pw * (drag.v[1] - drag.v[0]);
      S.view = [drag.v[0] - dx, drag.v[1] - dx]; redrawPlots();
    });
    cv.addEventListener("dblclick", () => { S.view = null; redrawPlots(); });
  }
  function redrawPlots() { dock.querySelectorAll("canvas.sim-plot").forEach((c) => c._draw && c._draw()); }
  function drawSiblings(x) { dock.querySelectorAll("canvas.sim-plot").forEach((c) => c._draw && c._draw(x)); }

  // ------------------------------------------------------------------ клики по схеме
  function onSelect(d) {
    if (!S.open || !d) return;
    const sel = d.sel || {};
    if (sel.port) addProbe({ port: sel.port });
    else if (sel.part) {
      const single = boardIdForSingle();
      const inst = single || currentInst() || (d.mode === "schematic" ? "" : "");
      const key = inst ? `${inst}/${sel.part}` : sel.part;
      S.selPart = key;
      addProbe({ part: key });
    } else if (sel.bport) {
      const inst = boardIdForSingle() || currentInst();
      if (inst) addProbe({ port: `${inst}.${sel.bport}` });
    } else if (sel.inst && S.tab === "params") { render(); }
  }
  function onCanvasClick(e) {
    if (!S.open) return;
    const t = e.target.closest && e.target.closest("#canvas [data-net]");
    if (!t || t.hasAttribute("data-port")) return;
    const i = t.getAttribute("data-i") || currentInst() || boardIdForSingle(), hole = t.getAttribute("data-h");
    if (!e.altKey && !e.shiftKey && !hole) return;
    if (hole && i) addProbe({ hole: `${i}:${hole}` });
    else if (t.dataset.net) addProbe({ net: t.dataset.net });
  }
  // раскраска отверстий по среднему напряжению цепи
  function colorNets() {
    const c = $("#canvas"); if (!c) return;
    const on = S.open && S.opts.colorNets && S.info?.net_mean;
    c.querySelectorAll("circle.hole[data-net]").forEach((e) => {
      const n = e.getAttribute("data-net");
      if (!on || !n) { e.style.fill = ""; e.removeAttribute("data-sim-v"); return; }
      const v = n === "0" ? 0 : S.info.net_mean[n];
      if (v === undefined) { e.style.fill = ""; return; }
      e.style.fill = voltColor(v);
      e.setAttribute("data-sim-v", v);
    });
  }
  function voltColor(v) {   // 0 В синий → 1,65 В зелёный → 3,3 В жёлтый → ≥9 В красный
    const stops = [[0, [40, 70, 200]], [1.65, [30, 160, 90]], [3.3, [230, 190, 30]], [9.5, [210, 40, 40]]];
    if (v <= stops[0][0]) return `rgb(${stops[0][1]})`;
    for (let k = 1; k < stops.length; k++) if (v <= stops[k][0]) {
      const [a, ca] = stops[k - 1], [b, cb] = stops[k], f = (v - a) / (b - a);
      return `rgb(${ca.map((x, j) => Math.round(x + (cb[j] - x) * f))})`;
    }
    return `rgb(${stops[3][1]})`;
  }
  // подсказка при наведении на отверстие
  document.addEventListener("mouseover", (e) => {
    if (!S.open || !S.info?.net_mean) return;
    const t = e.target.closest && e.target.closest("#canvas [data-net]");
    const sh = $("#statusHover");
    if (t && sh) {
      const n = t.getAttribute("data-net"), v = n === "0" ? 0 : S.info.net_mean[n];
      if (v !== undefined) setTimeout(() => { if (!sh.textContent.includes("⚡")) sh.textContent += `   ⚡ ${n}: ${fmt(v, "В")} (среднее)`; }, 0);
    }
  });

  // ------------------------------------------------------------------ вкладка «Параметры»
  async function ensureSchema() { if (!S.schema) S.schema = await api("/api/sim/schema"); return S.schema; }
  // Варианты макетки (FORMAT.md): вариант хранит только отличия, variants[].parts[id] = деталь | null.
  const findVariant = (b, vid) => (b?.variants || []).find((v) => v.id === vid) || null;
  function partsOf(i) {   // детали экземпляра с учётом его варианта
    const st = bb();
    const b = typeof i.board === "string" ? st.boards[i.board] : i.board;
    const v = findVariant(b, i.variant), patch = v?.parts || {};
    const out = (b?.parts || []).filter((p) => !(p.id in patch)).concat(Object.values(patch).filter(Boolean));
    return out;
  }
  function partSource(key) {   // где лежит деталь: {board, ref, part, variant, mirror}
    const st = bb(); if (!st) return null;
    const [iid, pid] = key.split("/");
    let board, ref, vid, mirror = null;
    if (st.schematic && st.mode !== "board") {
      const inst = st.schematic.instances.find((i) => i.id === iid);
      if (!inst) return null;
      board = typeof inst.board === "string" ? st.boards[inst.board] : inst.board;
      ref = typeof inst.board === "string" ? inst.board : null;
      vid = inst.variant;
    } else {
      board = st.boards[st.ref]; ref = st.ref; vid = st.variant;
      // в режиме варианта редактор правит копию st.eff и сам переносит отличия в вариант: правим и её
      mirror = vid && st.eff ? st.eff.parts?.find((p) => p.id === pid) : null;
    }
    const v = findVariant(board, vid);
    if (v && v.parts && v.parts[pid]) return { board, ref, part: v.parts[pid], variant: v.title || v.id, mirror, key };
    return { board, ref, part: board?.parts.find((p) => p.id === pid), variant: null, mirror, key };
  }
  function markDirty(ref, sch) {
    const st = bb(); if (!st) return;
    if (ref) st.dirty.add(ref);
    if (sch) st.dirty.add("#schematic");
    try { window.bb.refresh(); } catch (_) { /* перерисовка не обязательна */ }
  }
  function renderParams() {
    body.replaceChildren(h("div", { class: "sim-hint" }, "загрузка…"));
    ensureSchema().then((sc) => {
      const st = bb();
      const projBox = h("div", { class: "sim-pgrid" });
      const sch = st?.schematic;
      const simCfg = sch ? (sch.sim = sch.sim || {}) : null;
      for (const p of sc.project) projBox.append(...paramRow(p, simCfg ? simCfg[p.key] : undefined, (v) => {
        if (!simCfg) return;
        if (v === undefined) delete simCfg[p.key]; else simCfg[p.key] = v;
        markDirty(null, true); if (S.opts.autoRun) run();
      }, !simCfg));
      const parts = (S.info?.elements || []);
      const pick = h("select", { class: "sim-pick" }, h("option", { value: "" }, "— выберите деталь (или кликните её) —"),
        ...parts.map((e) => h("option", { value: e.key }, `${e.key} · ${e.kind}${e.model ? " " + e.model : ""}${e.value ? " " + e.value : ""}`)));
      pick.value = S.selPart || "";
      pick.addEventListener("change", () => { S.selPart = pick.value; renderParams(); });
      const partBox = h("div", {});
      const el = parts.find((e) => e.key === S.selPart);
      if (el) partBox.append(partEditor(el, sc));
      else if (!S.info) partBox.append(h("p", { class: "sim-hint" }, "Сначала запустите симуляцию на вкладке «Графики» — тогда здесь будут все детали с итоговыми параметрами."));
      body.replaceChildren(h("div", { class: "sim-cols" },
        h("div", {}, h("h4", {}, "Симуляция схемы"), sch ? projBox : h("p", { class: "sim-hint" }, "Общие настройки хранятся в файле схемы; откройте схему."),
          h("p", { class: "sim-hint" }, "Значения хранятся в поле «sim» схемы. Пустое поле — значение по умолчанию.")),
        h("div", {}, h("h4", {}, "Деталь"), h("div", { class: "sim-bar" }, pick), partBox)));
    }).catch((e) => body.replaceChildren(h("p", { class: "sim-err" }, e.message)));
  }
  function paramRow(spec, value, onset, disabled) {
    const title = h("label", { title: spec.help || "" }, spec.title, spec.unit ? h("small", {}, ` ${spec.unit}`) : null);
    let inp;
    if (spec.kind === "bool") {
      inp = h("select", { disabled }, h("option", { value: "" }, `по умолчанию (${spec.default ? "да" : "нет"})`), h("option", { value: "1" }, "да"), h("option", { value: "0" }, "нет"));
      inp.value = value === undefined ? "" : value ? "1" : "0";
      inp.addEventListener("change", () => onset(inp.value === "" ? undefined : inp.value === "1"));
    } else if (spec.kind === "choice") {
      inp = h("select", { disabled }, h("option", { value: "" }, `по умолчанию (${spec.default})`), ...spec.choices.map((c) => h("option", { value: c }, c)));
      inp.value = value ?? "";
      inp.addEventListener("change", () => onset(inp.value || undefined));
    } else {
      inp = h("input", { disabled, placeholder: String(spec.default), value: value ?? "", title: spec.help || "" });
      inp.addEventListener("change", () => { const t = inp.value.trim(); onset(t === "" ? undefined : (isNaN(+t.replace(",", ".")) ? t : +t.replace(",", "."))); });
    }
    return [title, inp];
  }
  function partEditor(el, sc) {
    const src = partSource(el.key);
    const specs = sc.kinds[el.kind] || [];
    const sch = bb()?.schematic;
    let scope = S.scope || "board";
    const scopeSel = h("select", {}, h("option", { value: "board" }, src?.variant
        ? `для варианта «${src.variant}» (в файле макетки)` : "для всех экземпляров (в файле макетки)"),
      sch ? h("option", { value: "inst" }, `только для ${el.key} (в файле схемы)`) : null);
    scopeSel.value = sch ? scope : "board";
    scopeSel.addEventListener("change", () => { S.scope = scopeSel.value; renderParams(); });
    const store = () => {
      if (scopeSel.value === "inst" && sch) {
        sch.sim = sch.sim || {}; sch.sim.parts = sch.sim.parts || {};
        return { obj: (sch.sim.parts[el.key] = sch.sim.parts[el.key] || {}), save: () => markDirty(null, true) };
      }
      if (!src?.part) return null;
      const obj = (src.part.sim = src.part.sim || {});
      if (src.mirror) src.mirror.sim = obj;      // та же ссылка: правка видна и в варианте, и в базе
      return { obj, save: () => markDirty(src.ref, false) };
    };
    const target = store();
    const grid = h("div", { class: "sim-pgrid" });
    for (const p of specs) {
      const cur = target?.obj[p.key];
      const row = paramRow(p, cur, (v) => {
        const t = store(); if (!t) return;
        if (v === undefined) delete t.obj[p.key]; else t.obj[p.key] = v;
        t.save(); if (S.opts.autoRun) run();
      }, !target);
      row[1].placeholder = String(el.params[p.key] ?? p.default);
      grid.append(...row);
    }
    return h("div", {},
      h("p", { class: "sim-hint" }, `${el.kind}${el.model ? " · модель " + el.model : ""}${el.value ? " · номинал " + el.value : ""}. ` +
        "Серым — действующее значение (умолчание, модель или номинал). Изменения сохраняются кнопкой «Сохранить» редактора."),
      h("div", { class: "sim-bar" }, "Записать:", scopeSel),
      grid,
      h("div", { class: "sim-bar" }, h("button", { onclick: () => addProbe({ part: el.key }) }, "＋ на графики"),
        h("button", { onclick: run }, "▶ пересчитать")));
  }

  // ------------------------------------------------------------------ вкладка «Виртуальный стенд»
  function stopStandPoll() { clearInterval(S.standTimer); S.standTimer = null; }
  async function pollStand() {
    try { S.stand = await api("/api/sim/stand"); } catch (e) { S.stand = { running: false, error: e.message }; }
    if (S.tab === "stand" && S.open) renderStandBody();
  }
  function renderStand() {
    body.replaceChildren(h("div", { class: "sim-stand" }));
    pollStand();
    stopStandPoll(); S.standTimer = setInterval(pollStand, 1000);
  }
  function renderStandBody() {
    const box = $(".sim-stand", body); if (!box) return;
    const s = S.stand || {};
    const cmd = s.port ? `python3 -m pbit --port ${s.port} measure 1 2 --quick` : "";
    const copy = (txt) => h("button", { title: "Скопировать", onclick: () => navigator.clipboard?.writeText(txt) }, "⧉");
    const head = s.running
      ? h("div", {},
        h("div", { class: "sim-bar" }, h("b", {}, "Стенд работает"), " порт ", h("code", {}, s.port), copy(s.port),
          h("span", { class: "sim-spacer" }),
          h("button", { onclick: snapshot, title: "Записать 2 мс живой схемы и показать на «Графиках»" }, "📷 снимок 2 мс"),
          h("button", { class: "danger", onclick: stopStand }, "■ Остановить")),
        h("div", { class: "sim-bar" }, "В терминале: ", h("code", {}, cmd), copy(cmd)),
        h("div", { class: "sim-bar sim-hint" },
          `ЦАП ${s.pins?.dac?.a}=${s.codes?.[0]}, ${s.pins?.dac?.b}=${s.codes?.[1]} · выходы ${s.pins?.out?.a}, ${s.pins?.out?.b} · ` +
          `команд ${s.counters?.commands ?? 0} · виртуальное время ${(s.t_virtual ?? 0).toFixed(3)} с · счёт ${(s.counters?.cpu_s ?? 0).toFixed(1)} с`))
      : h("div", {},
        h("p", {}, "Виртуальная ESP32 с прошивкой bench (те же команды set/meas/cap/pc/vd/filt/ver) на псевдотерминале. " +
          "Программы из pbit работают с ней без изменений, как с настоящим стендом."),
        h("div", { class: "sim-bar" }, h("button", { class: "sim-run", onclick: startStand }, "▶ Запустить стенд по этой схеме")),
        s.error ? h("p", { class: "sim-err" }, s.error) : null);
    const log = h("table", { class: "sim-log" }, h("tr", {}, h("th", {}, "t, мс"), h("th", {}, "команда"), h("th", {}, "ответ"), h("th", {}, "счёт, мс")),
      ...(s.log || []).slice().reverse().map((r) => h("tr", {}, h("td", {}, (r.t * 1e3).toFixed(2)), h("td", {}, h("code", {}, r.cmd)),
        h("td", {}, r.resp + (r.lines > 1 ? ` (+${r.lines - 1})` : "")), h("td", {}, r.cpu_ms))));
    box.replaceChildren(...[head, s.running ? log : null].filter(Boolean));
  }
  async function startStand() {
    try { S.stand = await api("/api/sim/stand/start", requestBody()); } catch (e) { S.stand = { running: false, error: e.message }; }
    renderStandBody();
  }
  async function stopStand() { await api("/api/sim/stand/stop", {}); pollStand(); }
  async function snapshot() {
    try {
      S.info = await api("/api/sim/stand/snapshot", { t_ms: 2 });
      await loadTraces(false); colorNets();
      S.tab = "plots"; render();
    } catch (e) { S.error = e.message; render(); }
  }

  // ------------------------------------------------------------------ вкладка «Терминал»
  // Несколько терминалов, как в VS Code: «симуляция» (копия проекта в среде, виртуальная ESP32 видна как
  // USB-порт, bbkit/sim/term.py) и «настоящая установка» (папка проекта, настоящие порты). Вывод каждого
  // копится на сервере; браузер опрашивает только открытый.
  const T = {
    token: null, terms: [], cur: null, loaded: false, timer: null, inflight: false, again: false,
    recent: JSON.parse(localStorage.getItem("sim.term.recent") || "[]"),
    hist: JSON.parse(localStorage.getItem("sim.term.hist") || "[]"), hi: -1,
    withStand: localStorage.getItem("sim.term.stand") !== "0", browse: null, error: "",
    useEnv: localStorage.getItem("sim.term.env") !== "0", project: null, env: null, envOpen: false, envMsg: "",
  };
  async function tapi(path, body) {
    if (!T.token) T.token = (await api("/api/sim/term/token")).token;
    const opt = { headers: { "X-BB-Token": T.token } };
    if (body !== undefined) Object.assign(opt, { method: "POST", body: JSON.stringify(body) }, { headers: { "X-BB-Token": T.token, "Content-Type": "application/json" } });
    const r = await fetch(path, opt);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { if (/ключ/.test(data.error || "")) T.token = null; throw new Error(data.error || r.statusText); }
    return data;
  }
  const curTerm = () => T.terms.find((x) => x.id === T.cur) || null;
  const newTermState = (r) => ({ id: r.id, kind: r.kind || "sim", lines: [""], col: 0, pos: 0, alive: r.alive !== false,
    cwd: r.cwd, port: r.port, project: r.project });
  function stopTermPoll() { clearTimeout(T.timer); T.timer = null; }
  function feed(text, t = curTerm()) {   // упрощённый терминал: \r, \b, \n; escape-последовательности выбрасываем
    if (!t) return;
    text = text.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "").replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)/g, "").replace(/\x1b[()][0-9A-B]|\x1b[=>78]/g, "");
    for (const ch of text) {
      if (ch === "\n") { t.lines.push(""); t.col = 0; }
      else if (ch === "\r") t.col = 0;
      else if (ch === "\b") t.col = Math.max(0, t.col - 1);
      else if (ch === "\x07" || ch < " " && ch !== "\t") continue;
      else {
        const L = t.lines[t.lines.length - 1];
        t.lines[t.lines.length - 1] = L.slice(0, t.col).padEnd(t.col, " ") + ch + L.slice(t.col + 1);
        t.col++;
      }
    }
    if (t.lines.length > 5000) t.lines.splice(0, t.lines.length - 5000);
  }
  async function loadTerms() {    // после перезагрузки страницы — вернуть открытые терминалы
    try {
      const r = await tapi("/api/sim/term/list");
      const known = new Map(T.terms.map((x) => [x.id, x]));
      T.terms = r.terms.map((x) => Object.assign(known.get(x.id) || newTermState(x), { alive: x.alive, cwd: x.cwd, port: x.port, project: x.project }));
      if (!curTerm()) T.cur = T.terms.length ? T.terms[T.terms.length - 1].id : null;
      T.loaded = true;
    } catch (e) { T.error = e.message; }
  }
  async function pollTerm() {
    stopTermPoll();
    if (T.inflight) { T.again = true; return; }   // один запрос за раз: иначе один кусок вывода придёт дважды
    const t = curTerm();
    if (!t) return;
    T.inflight = true;
    try {
      const r = await tapi(`/api/sim/term/read?id=${t.id}&pos=${t.pos}`);
      T.error = "";
      if (!r.running) { t.alive = false; t.gone = true; }
      else if (r.pos >= t.pos) {
        if (r.lost) feed("\n[… начало вывода отброшено …]\n", t);
        if (r.text) feed(r.text, t);
        t.pos = r.pos; t.alive = r.alive; t.cwd = r.cwd; t.port = r.port; t.project = r.project;
        if ((r.text || !r.alive) && t === curTerm()) drawTerm();
      }
    } catch (e) { T.error = e.message; }
    T.inflight = false;
    if (T.again) { T.again = false; return pollTerm(); }
    if (S.open && S.tab === "term") {
      if (!$(".sim-term", body)) return;
      updateTermBar();
      if (curTerm()?.alive) T.timer = setTimeout(pollTerm, 300);
    }
  }
  function drawTerm() {
    const out = $(".sim-term-out", body); if (!out) return;
    const t = curTerm();
    const stick = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
    out.textContent = t ? t.lines.join("\n") : "Нет открытых терминалов. Выберите папку проекта и нажмите «＋ Симуляция» или «＋ Настоящая установка».";
    out.classList.toggle("sim-term-real", t?.kind === "real");
    if (stick || t?.justOpened) { out.scrollTop = out.scrollHeight; if (t) t.justOpened = false; }
  }
  function updateTermBar() {
    const st = $(".sim-term-state", body); if (!st) return;
    const t = curTerm();
    st.className = "sim-term-state" + (T.error ? " sim-err" : "");
    st.textContent = T.error || (!t ? "" : !t.alive ? "оболочка завершилась" :
      t.kind === "real" ? `настоящая установка: ${t.cwd}, настоящие порты` :
      (t.project ? `симуляция в среде ${t.cwd} (копия ${t.project})` : `симуляция в ${t.cwd}`) + (t.port ? ` · ESP32 на ${t.port}` : " · без стенда"));
    const inp = $(".sim-term-in", body); if (inp) inp.disabled = !t?.alive;
    for (const b of body.querySelectorAll(".sim-term-tab")) {
      const x = T.terms.find((y) => y.id === +b.dataset.id);
      b.classList.toggle("dead", !x?.alive);
    }
  }
  function rememberDir(d) {
    T.recent = [d, ...T.recent.filter((x) => x !== d)].slice(0, 10);
    localStorage.setItem("sim.term.recent", JSON.stringify(T.recent));
  }
  async function startTerm(kind) {
    const cwd = $(".sim-term-dir", body).value.trim();
    if (!cwd) { T.error = "укажите папку проекта"; updateTermBar(); return; }
    try {
      const base = { cwd, kind, env: T.useEnv };
      const req = kind === "sim" && T.withStand ? Object.assign(base, { stand: true }, requestBody()) : Object.assign(base, { stand: false });
      const r = await tapi("/api/sim/term/start", req);
      rememberDir(r.project || cwd);
      const t = newTermState(r); t.justOpened = true;
      T.terms.push(t); T.cur = t.id;
      if (r.project && r.project !== T.project) { T.project = r.project; T.env = null; }
      T.error = ""; renderTerm();
      $(".sim-term-in", body)?.focus();
    } catch (e) { T.error = e.message; updateTermBar(); }
  }
  async function closeTerm(id) {
    try { await tapi("/api/sim/term/stop", { id }); } catch (e) { T.error = e.message; }
    const i = T.terms.findIndex((x) => x.id === id);
    if (i >= 0) T.terms.splice(i, 1);
    if (T.cur === id) T.cur = T.terms.length ? T.terms[Math.min(i, T.terms.length - 1)].id : null;
    renderTerm();
  }
  function switchTerm(id) { T.cur = id; const t = curTerm(); if (t) t.justOpened = true; renderTerm(); $(".sim-term-in", body)?.focus(); }
  async function sendTerm(data) {
    const t = curTerm(); if (!t) return;
    try { await tapi("/api/sim/term/write", { id: t.id, data }); } catch (e) { T.error = e.message; updateTermBar(); }
    setTimeout(pollTerm, 60);
  }
  async function complete(inp) {   // Tab: дополнение команд, файлов и $переменных, как в bash
    const t = curTerm(); if (!t) return;
    const caret = inp.selectionStart ?? inp.value.length;
    const line = inp.value.slice(0, caret), rest = inp.value.slice(caret);
    let r;
    try { r = await tapi("/api/sim/term/complete", { id: t.id, line }); } catch (e) { T.error = e.message; updateTermBar(); return; }
    const items = r.items || [];
    if (!items.length) return;
    let ins = items[0];
    if (items.length > 1) {
      ins = items.reduce((a, b) => { let i = 0; while (i < a.length && a[i] === b[i]) i++; return a.slice(0, i); });
      if (ins.length <= r.word.length) {      // дальше дописать нечего — показать варианты, как bash на второй Tab
        const shown = items.slice(0, 120);
        feed("\n" + shown.join("  ") + (items.length > shown.length ? `  … ещё ${items.length - shown.length}` : "") + "\n", t);
        drawTerm();
        const out = $(".sim-term-out", body); if (out) out.scrollTop = out.scrollHeight;
        return;
      }
    } else if (!ins.endsWith("/")) ins += " ";
    const head = line.slice(0, r.start) + ins;
    inp.value = head + rest;
    inp.setSelectionRange(head.length, head.length);
  }
  async function interrupt() {
    const t = curTerm(); if (!t) return;
    try { await tapi("/api/sim/term/signal", { id: t.id, name: "int" }); } catch (e) { T.error = e.message; }
    setTimeout(pollTerm, 60);
  }
  async function browse(path) {
    try { T.browse = await tapi("/api/sim/term/ls?path=" + encodeURIComponent(path || "~")); T.error = ""; } catch (e) { T.error = e.message; }
    renderBrowse();
  }
  function renderBrowse() {
    const box = $(".sim-term-browse", body); if (!box) return;
    const b = T.browse;
    if (!b) { box.hidden = true; return; }
    box.hidden = false;
    const pick = () => { $(".sim-term-dir", body).value = b.path; T.browse = null; renderBrowse(); };
    box.replaceChildren(
      h("div", { class: "sim-bar" }, h("code", {}, b.path),
        b.marks.length ? h("span", { class: "sim-hint" }, "есть: " + b.marks.join(", ")) : null,
        h("span", { class: "sim-spacer" }),
        h("button", { class: "sim-run", onclick: pick }, "Выбрать эту папку"),
        h("button", { onclick: () => { T.browse = null; renderBrowse(); } }, "Отмена")),
      h("div", { class: "sim-term-dirs" },
        b.parent ? h("button", { onclick: () => browse(b.parent) }, "↑ ..") : null,
        ...b.dirs.map((d) => h("button", { onclick: () => browse(b.path.replace(/\/$/, "") + "/" + d) }, "📁 " + d))));
  }
  async function renderTerm() {
    if (!T.loaded) { body.replaceChildren(h("p", { class: "sim-hint" }, "загрузка…")); await loadTerms(); if (S.tab !== "term") return; }
    const t = curTerm();
    if (t?.project) T.project = t.project;
    const dir = h("input", { class: "sim-term-dir", list: "sim-term-recent", placeholder: "папка проекта, например ~/p-bit", value: T.project || t?.cwd || T.recent[0] || "" });
    dir.addEventListener("keydown", (e) => { if (e.key === "Enter") startTerm("sim"); });
    const useEnv = h("input", { type: "checkbox", checked: T.useEnv });
    useEnv.addEventListener("change", () => { T.useEnv = useEnv.checked; localStorage.setItem("sim.term.env", T.useEnv ? "1" : "0"); });
    const stand = h("input", { type: "checkbox", checked: T.withStand });
    stand.addEventListener("change", () => { T.withStand = stand.checked; localStorage.setItem("sim.term.stand", T.withStand ? "1" : "0"); });
    const inp = h("input", { class: "sim-term-in", placeholder: "команда, Enter — выполнить; Tab — дополнить; ↑↓ — история; Ctrl+C — прервать", spellcheck: "false", autocomplete: "off" });
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        const v = inp.value; inp.value = ""; T.hi = -1;
        if (v.trim() && T.hist[0] !== v) { T.hist.unshift(v); T.hist.length = Math.min(T.hist.length, 200); localStorage.setItem("sim.term.hist", JSON.stringify(T.hist)); }
        sendTerm(v + "\n"); e.preventDefault();
      } else if (e.key === "Tab") {
        e.preventDefault();
        if (!e.shiftKey) complete(inp);
      } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        T.hi = Math.max(-1, Math.min(T.hist.length - 1, T.hi + (e.key === "ArrowUp" ? 1 : -1)));
        inp.value = T.hi < 0 ? "" : T.hist[T.hi]; e.preventDefault();
      } else if (e.ctrlKey && (e.key === "c" || e.key === "C") && inp.selectionStart === inp.selectionEnd) { interrupt(); e.preventDefault(); }
      else if (e.ctrlKey && (e.key === "d" || e.key === "D") && !inp.value) { sendTerm("\x04"); e.preventDefault(); }
      else if (e.ctrlKey && (e.key === "l" || e.key === "L")) { const c = curTerm(); if (c) { c.lines = [""]; c.col = 0; } drawTerm(); e.preventDefault(); }
    });
    const out = h("pre", { class: "sim-term-out", tabindex: "0" });
    out.addEventListener("click", () => { if (!getSelection().toString()) inp.focus(); });
    let nSim = 0, nReal = 0;
    const tabs = T.terms.map((x) => {
      const label = x.kind === "real" ? `⚙ настоящая ${++nReal}` : `◇ симуляция ${++nSim}`;
      return h("span", { class: "sim-term-tab" + (x.id === T.cur ? " on" : "") + (x.kind === "real" ? " real" : ""), "data-id": x.id },
        h("button", { class: "sim-term-tab-name", title: x.cwd, onclick: () => switchTerm(x.id) }, label),
        h("button", { class: "sim-term-tab-x", title: "Закрыть терминал", onclick: () => closeTerm(x.id) }, "×"));
    });
    body.replaceChildren(h("div", { class: "sim-term" },
      h("div", { class: "sim-bar" },
        h("span", { class: "sim-field" }, "Папка проекта"), dir,
        h("datalist", { id: "sim-term-recent" }, ...T.recent.map((d) => h("option", { value: d }))),
        h("button", { title: "Выбрать папку на этом компьютере", onclick: () => browse(dir.value.trim() || "~") }, "📁 Обзор…"),
        h("label", { class: "sim-field", title: "Симуляция работает в копии проекта: всё, что запишут программы, останется в среде, а не в папке проекта. Связи с проектом — в его файле .mounts" }, useEnv, "в среде (копии)"),
        h("label", { class: "sim-field", title: "Запустить виртуальную ESP32 по открытой схеме; программы в терминале симуляции увидят её как USB-порт" }, stand, "со стендом по этой схеме")),
      h("div", { class: "sim-bar sim-term-tabs" }, ...tabs,
        h("button", { class: "sim-run", title: "Новый терминал симуляции: копия проекта и виртуальная ESP32", onclick: () => startTerm("sim") }, "＋ Симуляция"),
        h("button", { class: "sim-real", title: "Новый терминал настоящей установки: папка проекта и настоящие порты", onclick: () => startTerm("real") }, "＋ Настоящая установка"),
        h("span", { class: "sim-spacer" }),
        t ? h("button", { onclick: interrupt, title: "Прервать программу (Ctrl+C)" }, "Ctrl+C") : null,
        T.project && T.useEnv ? h("button", { onclick: () => { T.envOpen = !T.envOpen; renderEnv(); } }, "⇄ Связи с проектом…") : null),
      h("div", { class: "sim-term-browse", hidden: true }),
      h("div", { class: "sim-bar sim-hint" }, h("span", { class: "sim-term-state" })),
      h("div", { class: "sim-env", hidden: true }),
      out, inp));
    renderBrowse(); renderEnv(); drawTerm(); updateTermBar();
    pollTerm();
  }

  // ------------------------------------------------------------------ среда: связи с проектом (.mounts)
  async function loadEnv() {
    try { T.env = await tapi("/api/sim/env/info"); } catch (e) { T.env = null; T.envMsg = e.message; }
    renderEnv();
  }
  async function envPost(path, b) {
    try { const r = await tapi(path, b); if (r.mounts) T.env = r; T.envMsg = r.text || (r.files !== undefined ? `скопировано файлов: ${r.files} → ${r.to}` : ""); }
    catch (e) { T.envMsg = e.message; }
    renderEnv();
  }
  function renderEnv() {
    const box = $(".sim-env", body); if (!box) return;
    box.hidden = !(T.envOpen && T.project && T.useEnv);
    if (box.hidden) return;
    if (!T.env) { box.replaceChildren(h("p", { class: "sim-hint" }, T.envMsg || "загрузка…")); loadEnv(); return; }
    const e = T.env;
    const kinds = { out: "среда → проект", in: "проект → среда", skip: "не копировать" };
    const mEnv = h("input", { placeholder: "папка в среде, напр. data/sim" }), mProj = h("input", { placeholder: "куда в проекте (или абсолютный путь)" });
    const xEnv = h("input", { placeholder: "что из среды" }), xOut = h("input", { placeholder: "куда на компьютере" });
    box.replaceChildren(
      h("div", { class: "sim-bar" }, h("b", {}, "Среда"), h("code", {}, e.env), "копия", h("code", {}, e.project),
        h("span", { class: "sim-spacer" }),
        h("button", { title: "Подтянуть в среду изменения из папки проекта (код и т. п.)", onclick: () => envPost("/api/sim/env/sync", {}) }, "↻ Обновить из проекта")),
      h("table", { class: "sim-log" },
        h("tr", {}, h("th", {}, "в среде"), h("th", {}, "связь"), h("th", {}, "в проекте"), h("th", {}, "")),
        ...e.mounts.map((m) => h("tr", {}, h("td", {}, h("code", {}, m.env)), h("td", {}, kinds[m.kind]), h("td", {}, m.proj ? h("code", {}, m.proj) : ""),
          h("td", {}, h("button", { title: "Убрать связь из .mounts", onclick: () => envPost("/api/sim/env/unmount", { env: m.env }) }, "×"))))),
      h("div", { class: "sim-bar" }, "Зеркало (запись в среде сразу копируется в проект):", mEnv, "→", mProj,
        h("button", { onclick: () => envPost("/api/sim/env/mount", { env: mEnv.value, proj: mProj.value }) }, "＋ связать")),
      h("div", { class: "sim-bar" }, "Экспорт один раз:", xEnv, "→", xOut,
        h("button", { onclick: () => envPost("/api/sim/env/export", { env: xEnv.value, out: xOut.value }) }, "⇪ скопировать")),
      h("div", { class: "sim-bar sim-hint" }, "Связи хранятся в файле .mounts проекта и применяются при каждом импорте. В терминале: mount_dir, unmount_dir, export_dir, " +
        "real КОМАНДА (запуск на настоящей установке; её результаты появятся в среде в папках ИМЯ@real), runs, compare_runs."),
      ...(T.envMsg ? [h("pre", { class: "sim-env-msg" }, T.envMsg)] : []));
  }

  // ------------------------------------------------------------------ вкладка «Сравнение»: симуляция vs реальность
  const C = { runs: null, a: localStorage.getItem("sim.cmp.a") || "", b: localStorage.getItem("sim.cmp.b") || "", res: null, filter: "", diffOnly: false, error: "" };
  async function renderCompare() {
    body.replaceChildren(h("p", { class: "sim-hint" }, "загрузка…"));
    try { C.runs = (await tapi("/api/sim/env/runs")).runs; C.error = ""; }
    catch (e) { C.runs = null; C.error = e.message; }
    if (C.runs) {
      const has = (p) => C.runs.some((r) => r.path === p);
      if (!has(C.a)) C.a = C.runs.find((r) => !r.real)?.path || "";
      if (!has(C.b)) C.b = C.runs.find((r) => r.real)?.path || C.runs.find((r) => r.path !== C.a)?.path || "";
    }
    drawCompare();
    if (C.a && C.b && !C.res) doCompare();
  }
  async function doCompare() {
    localStorage.setItem("sim.cmp.a", C.a); localStorage.setItem("sim.cmp.b", C.b);
    try { C.res = await tapi(`/api/sim/env/compare?a=${encodeURIComponent(C.a)}&b=${encodeURIComponent(C.b)}`); C.error = ""; }
    catch (e) { C.res = null; C.error = e.message; }
    drawCompare();
  }
  const fmtv = (v) => typeof v === "number" ? (Number.isInteger(v) ? String(v) : v.toPrecision(5)) : v === null ? "—" : String(v);
  function drawCompare() {
    if (S.tab !== "compare") return;
    if (!C.runs) {
      body.replaceChildren(h("p", { class: "sim-hint" }, (C.error ? C.error + ". " : "") +
        "Здесь сравниваются прогоны из среды: откройте папку проекта на вкладке «Терминал», запустите программу на симуляции, а на настоящей установке — командой real …"));
      return;
    }
    const sel = (val, set) => {
      const s = h("select", {}, ...C.runs.map((r) => h("option", { value: r.path }, `${r.real ? "● реальность" : "○ симуляция"} · ${r.path}${r.title ? " · " + r.title : ""}`)));
      s.value = val; s.addEventListener("change", () => { set(s.value); C.res = null; doCompare(); }); return s;
    };
    const filt = h("input", { placeholder: "фильтр, напр. VT или tau", value: C.filter });
    filt.addEventListener("input", () => { C.filter = filt.value; drawTable(); });
    const only = h("input", { type: "checkbox", checked: C.diffOnly });
    only.addEventListener("change", () => { C.diffOnly = only.checked; drawTable(); });
    const tbl = h("div", { class: "sim-cmp-table" }), figs = h("div", { class: "sim-cmp-figs" });
    function drawTable() {
      if (!C.res) { tbl.replaceChildren(C.error ? h("p", { class: "sim-err" }, C.error) : ""); return; }
      const f = C.filter.toLowerCase();
      const rows = (C.res.rows || []).filter((r) => (!f || (r.file + ":" + r.key).toLowerCase().includes(f)) && (!C.diffOnly || JSON.stringify(r.a) !== JSON.stringify(r.b)));
      tbl.replaceChildren(h("table", { class: "sim-log sim-cmp" },
        h("tr", {}, h("th", {}, "величина"), h("th", {}, "А"), h("th", {}, "Б"), h("th", {}, "Б − А"), h("th", {}, "%")),
        ...rows.map((r) => {
          const big = r.rel !== undefined && r.rel !== null && Math.abs(r.rel) > 0.1;
          return h("tr", { class: big ? "sim-cmp-big" : "" }, h("td", {}, h("small", {}, r.file.replace(/\.json$/, "") + " "), r.key),
            h("td", {}, fmtv(r.a)), h("td", {}, fmtv(r.b)), h("td", {}, r.diff !== undefined ? fmtv(r.diff) : ""),
            h("td", {}, r.rel !== undefined && r.rel !== null ? (r.rel * 100).toFixed(1) : ""));
        })),
        ...(rows.length ? [] : [h("p", { class: "sim-hint" }, "нет общих величин")]));
    }
    drawTable();
    if (C.res?.figs?.length) {
      const src = (run, f) => `/api/sim/env/file?path=${encodeURIComponent(run + "/" + f)}&t=${T.token}`;
      figs.replaceChildren(...C.res.figs.map((f) => h("div", { class: "sim-cmp-fig" }, h("div", { class: "sim-hint" }, f),
        h("div", { class: "sim-cmp-pair" }, h("img", { src: src(C.res.a, f), loading: "lazy", title: "А: " + C.res.a }), h("img", { src: src(C.res.b, f), loading: "lazy", title: "Б: " + C.res.b })))));
    }
    body.replaceChildren(h("div", { class: "sim-compare" },
      h("div", { class: "sim-bar" }, "А", sel(C.a, (v) => (C.a = v)), "Б", sel(C.b, (v) => (C.b = v)),
        h("button", { title: "Поменять местами", onclick: () => { [C.a, C.b] = [C.b, C.a]; C.res = null; doCompare(); } }, "⇄"),
        h("button", { onclick: renderCompare, title: "Перечитать список прогонов" }, "↻")),
      h("div", { class: "sim-bar" }, filt, h("label", { class: "sim-field" }, only, "только различия"),
        C.res ? h("span", { class: "sim-hint" }, `общих величин ${C.res.rows.length}` + (C.res.figs.length ? ` · графиков ${C.res.figs.length}` : "")) : null),
      tbl, figs));
  }

  // ------------------------------------------------------------------ старт
  window.BBSim = { open: () => setOpen(true), run, addProbe, state: S };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", build); else build();
})();

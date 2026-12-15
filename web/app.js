/* Редактор макеток и схем p-bit. Картинку рисует сервер (bbkit/render.py), здесь —
   состояние, клики и формы. Формат файлов: tools/breadboard/FORMAT.md.

   Два режима:
     schematic — схема: экземпляры макеток (из файлов *.board.json), связи между выходами;
     board     — редактирование одной макетки (общей для всех её экземпляров).
   Для других модулей (симуляция) есть хук: window.bb (состояние) и событие "bb:select". */
"use strict";

const P = 18;
const $ = (s) => document.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k.nodeType ? k : String(k));
  return e;
};

let LIB = { kinds: {}, presets: {}, pin_names: {}, port_dirs: {} };
const st = {
  schematic: null,       // объект схемы или null (открыт отдельный файл макетки)
  schPath: "",           // путь схемы в папке проектов
  boards: {},            // {ссылка: макетка}; ссылки — относительно папки схемы (или пути в папке проектов)
  dirty: new Set(),      // изменённые макетки (ссылки) и "#schematic"
  mode: "schematic",     // schematic | board
  ref: null,             // какая макетка открыта в режиме board
  files: [],
};
let sel = {};            // {inst} | {port} | {link} | {part} | {bport}
let tool = { type: "select" };  // select | place | port | connect
let undoStack = [], redoStack = [];
let view = { s: 1, tx: 20, ty: 20 };
let lastViewBox = null;
let pv = { value: "", model: "", text: "", portName: "", dipSize: 8, preset: "esp32_devkit_30" };
window.bb = { st, get sel() { return sel; }, refresh: () => refresh() };

// ------------------------------------------------------------------ утилиты
async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const ct = r.headers.get("Content-Type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(data.error || data);
  return data;
}
const dirname = (p) => (p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "");
function joinPath(dir, rel) {
  const parts = (dir ? dir.split("/") : []).concat(rel.split("/"));
  const out = [];
  for (const x of parts) { if (x === "..") out.pop(); else if (x && x !== ".") out.push(x); }
  return out.join("/");
}
function relPath(fromDir, to) {
  const a = fromDir ? fromDir.split("/") : [], b = to.split("/");
  let i = 0; while (i < a.length && i < b.length - 1 && a[i] === b[i]) i++;
  return [...Array(a.length - i).fill(".."), ...b.slice(i)].join("/");
}
const boardFilePath = (ref) => (st.schematic ? joinPath(dirname(st.schPath), ref) : ref);
const slug = (s) => (String(s || "x").trim().replace(/[\\/:*?"<>|\s]+/g, "_") || "x");
const prettyHole = (h) => String(h).replace("-", "−");
function normHole(s) {
  const m = String(s).trim().match(/^([a-jA-J]|[LRlr]\s*[+\-−–])\s*(\d+)$/);
  if (!m) return null;
  let c = m[1].replace(/\s/g, "").replace(/[−–]/, "-");
  c = c.length === 2 ? c.toUpperCase() : c.toLowerCase();
  return c + +m[2];
}
function nextId(prefix, used) { const s = new Set(used); let n = 1; while (s.has(prefix + n)) n++; return prefix + n; }
const badId = (v) => !v || /[.\s:/]/.test(v);
const curBoard = () => (st.mode === "board" ? st.boards[st.ref] : null);
const inst = (id) => st.schematic?.instances.find((i) => i.id === id);
const boardOf = (i) => (i ? st.boards[i.board] : null);
function endpoints() {
  if (!st.schematic) return [];
  return st.schematic.instances.flatMap((i) => (boardOf(i)?.ports || []).map((p) => `${i.id}.${p.name}`));
}
function portColor(p) { return p.color || LIB.port_dirs[p.dir || ""]?.color || "#6c3483"; }

// ------------------------------------------------------------------ история
const snap = () => JSON.stringify({ schematic: st.schematic, boards: st.boards });
function change(fn, { ref = undefined, sch = false } = {}) {
  undoStack.push(snap()); if (undoStack.length > 200) undoStack.shift();
  redoStack = [];
  fn();
  if (ref) st.dirty.add(ref);
  if (sch) st.dirty.add("#schematic");
  persist(); refresh();
}
const changeBoard = (fn) => change(fn, { ref: st.ref });
const changeSch = (fn) => change(fn, { sch: true });
function restore(s) { const o = JSON.parse(s); st.schematic = o.schematic; st.boards = o.boards; fixSel(); persist(); refresh(); }
function undo() { if (undoStack.length) { redoStack.push(snap()); restore(undoStack.pop()); } }
function redo() { if (redoStack.length) { undoStack.push(snap()); restore(redoStack.pop()); } }
function persist() {
  localStorage.setItem("bb2.state", JSON.stringify({ schematic: st.schematic, schPath: st.schPath, boards: st.boards,
    dirty: [...st.dirty], mode: st.mode, ref: st.ref }));
}
function fixSel() {
  if (st.mode === "board" && !st.boards[st.ref]) st.mode = "schematic";
  if (sel.inst && !inst(sel.inst)) sel = {};
  if (sel.part && !curBoard()?.parts.find((p) => p.id === sel.part)) sel = {};
}

// ------------------------------------------------------------------ отрисовка
let renderSeq = 0, renderTimer = null;
function refresh() {
  document.body.dataset.mode = st.mode;
  renderTop(); renderLeft(); renderInspector();
  clearTimeout(renderTimer); renderTimer = setTimeout(renderCanvas, 25);
}
async function renderCanvas() {
  const seq = ++renderSeq;
  let res;
  try {
    if (st.mode === "board") res = await api("/api/render", { mode: "board", board: curBoard() });
    else if (st.schematic) res = await api("/api/render", { mode: "schematic", schematic: st.schematic, boards: st.boards, interactive: true });
    else res = { svg: '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="160" viewBox="0 0 420 160"><text x="210" y="80" text-anchor="middle" fill="#888" font-size="14">Откройте схему или макетку слева</text></svg>', report: { errors: [], warnings: [] } };
  } catch (e) { setReport({ errors: ["сервер: " + e.message], warnings: [] }); return; }
  if (seq !== renderSeq) return;
  const c = $("#canvas");
  c.innerHTML = res.svg;
  const vb = c.querySelector("svg").getAttribute("viewBox").split(/\s+/).map(Number);
  if (lastViewBox) { view.tx += (vb[0] - lastViewBox[0]) * view.s; view.ty += (vb[1] - lastViewBox[1]) * view.s; }
  lastViewBox = vb;
  applyView(); decorate(); setReport(res.report);
}
function applyView() { $("#canvas").style.transform = `translate(${view.tx}px, ${view.ty}px) scale(${view.s})`; }
function fit() {
  const svg = $("#canvas svg"); if (!svg) return;
  const r = $("#canvasWrap").getBoundingClientRect();
  const w = +svg.getAttribute("width"), h = +svg.getAttribute("height");
  view.s = Math.min(r.width / w, r.height / h, 2) * 0.97;
  view.tx = (r.width - w * view.s) / 2; view.ty = (r.height - h * view.s) / 2;
  applyView();
}
function decorate() {
  const c = $("#canvas");
  c.querySelectorAll(".inst").forEach((g) => g.classList.toggle("sel", st.mode === "schematic" && g.dataset.i === sel.inst));
  c.querySelectorAll(".part").forEach((g) => g.classList.toggle("sel", g.dataset.p === sel.part));
  c.querySelectorAll(".port").forEach((g) => g.classList.toggle("sel", g.dataset.port === sel.port || (st.mode === "board" && g.dataset.port?.split(".")[1] === sel.bport)));
  if (tool.type === "place" || tool.type === "port") for (const h of tool.picked || []) c.querySelector(`.hole[data-h="${h}"]`)?.classList.add("picked");
  if (tool.type === "connect" && tool.first) c.querySelector(`.port[data-port="${CSS.escape(tool.first)}"]`)?.classList.add("first");
}
function highlight({ net = null, ports = [] } = {}) {
  const c = $("#canvas");
  c.querySelectorAll(".hl").forEach((e) => e.classList.remove("hl"));
  if (net) c.querySelectorAll(`.hole[data-net="${CSS.escape(net)}"]`).forEach((e) => e.classList.add("hl"));
  for (const p of ports) c.querySelector(`.port[data-port="${CSS.escape(p)}"]`)?.classList.add("hl");
}
function setReport(rep) {
  const s = $("#statusReport");
  s.className = rep.errors.length ? "bad" : rep.warnings.length ? "warn" : "";
  s.textContent = rep.errors.length ? `ошибок: ${rep.errors.length}, предупреждений: ${rep.warnings.length}`
    : rep.warnings.length ? `предупреждений: ${rep.warnings.length}` : "проверка: OK";
  const box = $("#reportBox"); box.innerHTML = "";
  rep.errors.forEach((e) => box.append(el("div", { class: "err" }, "✖ " + e)));
  rep.warnings.forEach((w) => box.append(el("div", { class: "warn" }, "⚠ " + w)));
}
function setTool(t) {
  tool = t;
  document.body.dataset.tool = t.type;
  let text = "";
  if (t.type === "place") {
    const i = t.picked.length;
    text = `${LIB.kinds[t.kind]?.title || t.kind} ${t.id}: кликните отверстие для ножки ${t.pinNames[i] || i + 1} (${i + 1} из ${t.need}). Esc — закончить.`;
  } else if (t.type === "port") text = `Выход «${t.name}»: кликните отверстие. Esc — отмена.`;
  else if (t.type === "connect") text = t.first ? `От ${t.first}: кликните второй выход. Esc — отмена.` : "Кликните первый выход, затем второй. Esc — выйти из режима.";
  $("#hint").textContent = text; $("#hint").style.display = text ? "block" : "none";
  $("#btnConnect")?.classList.toggle("on", t.type === "connect");
  decorate();
}

// ------------------------------------------------------------------ верхняя панель
function renderTop() {
  const d = st.dirty.size;
  $("#docTitle").textContent = st.mode === "board"
    ? `Макетка: ${curBoard()?.title || st.ref}  ·  ${boardFilePath(st.ref)}`
    : st.schematic ? `Схема: ${st.schematic.name || "без имени"}  ·  ${st.schPath || "не сохранена"}` : "";
  $("#btnSave").textContent = d ? `Сохранить (${d})` : "Сохранить";
  $("#btnBack").hidden = !(st.mode === "board" && st.schematic);
  $("#btnSheet").hidden = st.mode !== "board";
}

// ------------------------------------------------------------------ левая панель
async function loadFiles() {
  try {
    const r = await api("/api/files");
    st.files = r.files; $("#dirInput").value = r.dir;
  } catch (e) { st.files = []; }
  renderLeft();
}
function renderLeft() {
  const fl = $("#fileList"); fl.innerHTML = "";
  for (const [kind, title] of [["schematic", "Схемы"], ["board", "Макетки"]]) {
    fl.append(el("li", { class: "group" }, title));
    for (const f of st.files.filter((x) => x.kind === kind)) {
      const isOpen = kind === "schematic" ? f.path === st.schPath : st.mode === "board" && boardFilePath(st.ref) === f.path;
      const li = el("li", { class: isOpen ? "sel" : "", title: f.path, onclick: () => openFile(f.path) },
        el("span", { class: "fname" }, f.path), el("span", { class: "muted" }, f.title));
      if (kind === "board" && st.schematic) li.append(el("button", { class: "mini", title: "добавить экземпляр в схему", onclick: (e) => { e.stopPropagation(); addInstance(f.path); } }, "+ в схему"));
      fl.append(li);
    }
  }
  const sch = $("#schPanel"); sch.hidden = !st.schematic;
  if (!st.schematic) return;
  const il = $("#instList"); il.innerHTML = "";
  for (const i of st.schematic.instances) {
    const b = boardOf(i);
    il.append(el("li", { class: sel.inst === i.id ? "sel" : "", onclick: () => select({ inst: i.id }), ondblclick: () => openBoard(i.board) },
      el("b", {}, i.id), el("span", { class: "muted" }, `${b?.title || "⚠ нет файла " + i.board}${i.view === "block" ? " · блок" : ""}`)));
  }
  const ll = $("#linkList"); ll.innerHTML = "";
  st.schematic.links.forEach((l, n) => {
    ll.append(el("li", { class: sel.link === n ? "sel" : "", onclick: () => select({ link: n }),
      onmouseenter: () => highlight({ ports: [l.from, l.to] }), onmouseleave: () => highlight() },
      `${l.from} ⇄ ${l.to}`, el("span", { class: "x", title: "удалить", onclick: (e) => { e.stopPropagation(); changeSch(() => st.schematic.links.splice(n, 1)); sel = {}; } }, "✕")));
  });
  const eps = endpoints();
  for (const id of ["#linkFrom", "#linkTo"]) {
    const s = $(id), old = s.value; s.innerHTML = "";
    eps.forEach((e) => s.append(el("option", { value: e }, e)));
    if (eps.includes(old)) s.value = old;
  }
  const gs = $("#groundSel"), g = st.schematic.ground?.[0] || ""; gs.innerHTML = "";
  gs.append(el("option", { value: "" }, "авто: выходы с направлением «земля»"));
  eps.forEach((e) => gs.append(el("option", { value: e }, e)));
  gs.value = g;
}

// ------------------------------------------------------------------ файлы
function resetView() { lastViewBox = null; sel = {}; setTool({ type: "select" }); setTimeout(fit, 150); }
async function openFile(path) {
  if (st.dirty.size && !confirm("Есть несохранённые изменения. Открыть другой файл без сохранения?")) return;
  try {
    const r = await api("/api/file?path=" + encodeURIComponent(path));
    undoStack = []; redoStack = []; st.dirty = new Set();
    if (r.kind === "schematic") {
      st.schematic = r.data; st.schPath = r.path; st.boards = r.boards; st.mode = "schematic"; st.ref = null;
      if (r.errors?.length) alert(r.errors.join("\n"));
    } else {
      st.schematic = null; st.schPath = ""; st.boards = { [r.path]: r.data }; st.mode = "board"; st.ref = r.path;
    }
    persist(); resetView(); refresh();
  } catch (e) { alert("Не открылся файл: " + e.message); }
}
async function addInstance(filePath) {
  const ref = relPath(dirname(st.schPath), filePath);
  if (!st.boards[ref]) {
    try { st.boards[ref] = (await api("/api/file?path=" + encodeURIComponent(filePath))).data; }
    catch (e) { return alert(e.message); }
  }
  const b = st.boards[ref];
  const base = (b.id || "B").replace(/[^A-Za-zА-Яа-я]/g, "").slice(0, 3).toUpperCase() || "B";
  const id = nextId(base, st.schematic.instances.map((i) => i.id));
  changeSch(() => st.schematic.instances.push({ id, board: ref, position: freeSpot(), rotation: 0, view: "full" }));
  select({ inst: id }); setTimeout(fit, 150);
}
function freeSpot() {
  let x = 0;
  for (const s of $("#canvas").querySelectorAll(".inst-bg")) { const b = s.getBBox(); x = Math.max(x, b.x + b.width + 160); }
  return [Math.round(x / 9) * 9, 0];
}
function openBoard(ref) {
  if (!st.boards[ref]) return alert("Нет файла макетки " + ref);
  st.mode = "board"; st.ref = ref; persist(); resetView(); refresh();
}
function backToSchematic() { st.mode = "schematic"; st.ref = null; persist(); resetView(); refresh(); }
async function saveAll() {
  try {
    if (st.schematic && (!st.schPath || st.dirty.has("#schematic"))) {
      if (!st.schPath) {
        const p = prompt("Сохранить схему в папку проектов как:", slug(st.schematic.name) + ".schematic.json");
        if (!p) return; st.schPath = p.endsWith(".json") ? p : p + ".schematic.json";
      }
      await api("/api/file", { path: st.schPath, data: st.schematic });
      st.dirty.delete("#schematic");
    }
    for (const ref of [...st.dirty]) {
      if (ref === "#schematic") continue;
      await api("/api/file", { path: boardFilePath(ref), data: st.boards[ref] });
      st.dirty.delete(ref);
    }
    $("#savedAs").textContent = "сохранено " + new Date().toLocaleTimeString();
    persist(); loadFiles(); refresh();
  } catch (e) { alert("Не сохранилось: " + e.message); }
}
function newSchematic() {
  if (st.dirty.size && !confirm("Есть несохранённые изменения. Начать новую схему?")) return;
  st.schematic = { format: LIB.schematic_format, name: "Новая схема", instances: [], links: [], ground: [] };
  st.schPath = ""; st.boards = {}; st.dirty = new Set(["#schematic"]); st.mode = "schematic"; st.ref = null;
  undoStack = []; persist(); resetView(); refresh();
}
function newBoard() {
  const name = prompt("Имя файла новой макетки (в папке проектов):", "boards/new.board.json");
  if (!name) return;
  const path = name.endsWith(".json") ? name : name + ".board.json";
  const id = slug(path.split("/").pop().replace(/\.board\.json$|\.json$/, ""));
  const rows = Math.max(2, Math.min(200, +prompt("Сколько рядов?", "30") || 30));
  const b = { format: LIB.board_format, id, title: id, rows, rails: true, parts: [], ports: [], notes: [] };
  const ref = st.schematic ? relPath(dirname(st.schPath), path) : path;
  if (st.boards[ref]) return alert("Такая макетка уже открыта");
  change(() => { st.boards[ref] = b; }, { ref });
  if (st.schematic) {
    const iid = nextId(id.slice(0, 3).toUpperCase(), st.schematic.instances.map((i) => i.id));
    changeSch(() => st.schematic.instances.push({ id: iid, board: ref, position: freeSpot(), rotation: 0, view: "full" }));
  }
  openBoard(ref);
}
function download(name, text, type = "application/json") {
  const a = el("a", { href: URL.createObjectURL(new Blob([text], { type })), download: name });
  document.body.append(a); a.click(); a.remove();
}

// ------------------------------------------------------------------ инспектор
const field = (label, input) => [el("label", {}, label), input];
function inp(value, onchange, attrs = {}) {
  const i = el("input", { value: value ?? "", ...attrs });
  i.addEventListener("change", () => onchange(i.type === "number" ? +i.value : i.type === "checkbox" ? i.checked : i.value));
  if (attrs.type === "checkbox") i.checked = !!value;
  return i;
}
function selectBox(options, value, onchange) {
  const s = el("select", {}, options.map(([v, t]) => el("option", { value: v }, t)));
  s.value = value ?? ""; s.addEventListener("change", () => onchange(s.value)); return s;
}
function textarea(value, onchange, attrs = {}) {
  const t = el("textarea", attrs); t.value = value || ""; t.onchange = () => onchange(t.value); return t;
}

function renderInspector() {
  const box = $("#inspector"); box.innerHTML = "";
  if (st.mode === "board") {
    const b = curBoard(); if (!b) return;
    const p = sel.part && b.parts.find((x) => x.id === sel.part);
    if (p) return inspectPart(box, b, p);
    return inspectBoard(box, b);
  }
  if (!st.schematic) { box.append(el("p", { class: "muted" }, "Откройте схему или макетку в списке слева, или создайте новую.")); return; }
  if (sel.link !== undefined && st.schematic.links[sel.link]) return inspectLink(box, sel.link);
  if (sel.port) return inspectEndpoint(box, sel.port);
  if (sel.inst && inst(sel.inst)) return inspectInstance(box, inst(sel.inst));
  box.append(el("h3", {}, "Схема"),
    el("div", { class: "grid" }, field("название", inp(st.schematic.name, (v) => changeSch(() => (st.schematic.name = v))))),
    el("h3", {}, "Как пользоваться"),
    el("ul", { class: "muted help" },
      el("li", {}, "Макетки — отдельные файлы. «+ в схему» у файла слева добавляет экземпляр; одну макетку можно добавить много раз (P1, P2 …)."),
      el("li", {}, "Связи не рисуются проводами: у выхода пишется, куда он подключён (⇄ ESP.IO34). Наведите на выход — подсветится его пара."),
      el("li", {}, "«Соединить кликами»: клик по одному выходу, потом по другому."),
      el("li", {}, "Экземпляр можно свернуть в блок: останутся управляющие и подключённые выходы."),
      el("li", {}, "Двойной клик по экземпляру — редактировать его макетку."),
      el("li", {}, "Колесо — масштаб, перетаскивание фона — сдвиг, перетаскивание макетки — перестановка. R — поворот, Del — удалить, Ctrl+Z/Ctrl+S.")));
}

function inspectInstance(box, i) {
  const b = boardOf(i);
  box.append(el("h3", {}, "Экземпляр макетки"));
  box.append(el("div", { class: "grid" },
    field("id", inp(i.id, (v) => renameInstance(i, String(v).trim()))),
    field("макетка", el("span", { class: "muted" }, i.board)),
    field("вид", selectBox([["full", "макетка целиком"], ["block", "блок с выходами"]], i.view, (v) => changeSch(() => (i.view = v)))),
    field("x, y", el("div", { class: "row" },
      inp(i.position[0], (v) => changeSch(() => (i.position[0] = v)), { type: "number", style: "width:5em" }),
      inp(i.position[1], (v) => changeSch(() => (i.position[1] = v)), { type: "number", style: "width:5em" })))));
  box.append(el("div", { class: "row" },
    el("button", { onclick: () => changeSch(() => (i.rotation = (i.rotation + 270) % 360)) }, "⟲ 90°"),
    el("button", { onclick: () => changeSch(() => (i.rotation = (i.rotation + 90) % 360)) }, "⟳ 90°"),
    el("span", { class: "muted" }, `${i.rotation}°`)));
  if (b) {
    box.append(el("h3", {}, `Выходы ${i.id}`));
    const ul = el("ul", { class: "list small" });
    const peers = linksOf();
    for (const p of b.ports) {
      const ep = `${i.id}.${p.name}`;
      ul.append(el("li", { onclick: () => select({ port: ep }), onmouseenter: () => highlight({ ports: [ep, ...(peers[ep] || [])] }), onmouseleave: () => highlight() },
        el("span", { class: "swatch", style: `background:${portColor(p)}` }), el("b", {}, p.name), p.control ? "⚑" : "",
        el("span", { class: "muted" }, (peers[ep] || []).map((x) => "⇄ " + x).join(", ") || "не подключён")));
    }
    box.append(ul);
  }
  box.append(el("div", { class: "row" },
    el("button", { onclick: () => openBoard(i.board) }, "Редактировать макетку"),
    el("button", { onclick: () => duplicateInstance(i) }, "Ещё экземпляр"),
    el("button", { class: "danger", onclick: () => deleteInstance(i) }, "Удалить из схемы")));
  if (b && Object.values(st.schematic.instances).filter((x) => x.board === i.board).length > 1)
    box.append(el("p", { class: "muted" }, "Макетка общая для нескольких экземпляров: правка меняет их все."));
}
function linksOf() {
  const m = {};
  for (const l of st.schematic?.links || []) { (m[l.from] ||= []).push(l.to); (m[l.to] ||= []).push(l.from); }
  return m;
}
function renameInstance(i, v) {
  if (badId(v)) return alert("id без точек, пробелов и /");
  if (inst(v)) return alert("такой id уже есть");
  const old = i.id;
  changeSch(() => {
    i.id = v;
    const fix = (e) => (e.startsWith(old + ".") ? v + e.slice(old.length) : e);
    for (const l of st.schematic.links) { l.from = fix(l.from); l.to = fix(l.to); }
    st.schematic.ground = st.schematic.ground.map(fix);
    sel = { inst: v };
  });
}
function duplicateInstance(i) {
  const id = nextId(i.id.replace(/\d+$/, "") || "P", st.schematic.instances.map((x) => x.id));
  changeSch(() => st.schematic.instances.push({ ...JSON.parse(JSON.stringify(i)), id, position: [i.position[0], i.position[1] + 300] }));
  select({ inst: id });
}
function deleteInstance(i) {
  if (!confirm(`Убрать ${i.id} из схемы вместе с его связями? Файл макетки останется.`)) return;
  changeSch(() => {
    st.schematic.instances = st.schematic.instances.filter((x) => x !== i);
    st.schematic.links = st.schematic.links.filter((l) => !l.from.startsWith(i.id + ".") && !l.to.startsWith(i.id + "."));
    sel = {};
  });
}
function inspectEndpoint(box, ep) {
  const [iid, name] = [ep.slice(0, ep.indexOf(".")), ep.slice(ep.indexOf(".") + 1)];
  const p = boardOf(inst(iid))?.ports.find((x) => x.name === name);
  box.append(el("h3", {}, "Выход " + ep));
  if (p) box.append(el("p", {}, el("span", { class: "swatch", style: `background:${portColor(p)}` }), ` ${LIB.port_dirs[p.dir || ""]?.title || ""}${p.control ? ", управляющий" : ""}, отверстие ${prettyHole(p.hole)}`, p.note ? el("br") : "", p.note || ""));
  const peers = linksOf()[ep] || [];
  box.append(el("h3", {}, "Подключён к"));
  const ul = el("ul", { class: "list small" });
  st.schematic.links.forEach((l, n) => {
    if (l.from !== ep && l.to !== ep) return;
    const other = l.from === ep ? l.to : l.from;
    ul.append(el("li", { onclick: () => select({ port: other }) }, "⇄ " + other,
      el("span", { class: "x", onclick: (e) => { e.stopPropagation(); changeSch(() => st.schematic.links.splice(n, 1)); } }, "✕")));
  });
  if (!peers.length) ul.append(el("li", { class: "muted" }, "ни к чему"));
  box.append(ul);
  const s = selectBox(endpoints().filter((e) => e !== ep && !peers.includes(e)).map((e) => [e, e]), "", () => {});
  box.append(el("div", { class: "row" }, s, el("button", { onclick: () => s.value && changeSch(() => st.schematic.links.push({ from: ep, to: s.value })) }, "+ связь")));
  box.append(el("div", { class: "row" }, el("button", { onclick: () => select({ inst: iid }) }, "← к " + iid)));
}
function inspectLink(box, n) {
  const l = st.schematic.links[n];
  const eps = endpoints().map((e) => [e, e]);
  box.append(el("h3", {}, "Связь"), el("div", { class: "grid" },
    field("от", selectBox(eps, l.from, (v) => changeSch(() => (l.from = v)))),
    field("к", selectBox(eps, l.to, (v) => changeSch(() => (l.to = v)))),
    field("подпись", inp(l.label, (v) => changeSch(() => (l.label = v || undefined))))));
  box.append(el("div", { class: "row" }, el("button", { class: "danger", onclick: () => { changeSch(() => st.schematic.links.splice(n, 1)); sel = {}; refresh(); } }, "Удалить связь")));
}

// ---- режим макетки
function inspectBoard(box, b) {
  box.append(el("h3", {}, "Макетка"));
  box.append(el("div", { class: "grid" },
    field("id", inp(b.id, (v) => { if (badId(v)) return alert("id без точек и пробелов"); changeBoard(() => (b.id = v)); })),
    field("название", inp(b.title, (v) => changeBoard(() => (b.title = v)))),
    field("рядов", inp(b.rows, (v) => changeBoard(() => (b.rows = Math.max(2, Math.min(200, v | 0)))), { type: "number", min: 2, max: 200 })),
    field("шины ±", inp(b.rails !== false, (v) => changeBoard(() => (b.rails = v)), { type: "checkbox" })),
    field("шины разрезаны", inp(!!b.split_rails, (v) => changeBoard(() => (b.split_rails = v)), { type: "checkbox" }))));
  box.append(el("label", { class: "muted" }, "подзаголовок листа"), textarea(b.description, (v) => changeBoard(() => (b.description = v)), { style: "min-height:34px" }));

  box.append(el("h3", {}, "Добавить деталь (кликами по отверстиям)"));
  box.append(el("div", { class: "grid" },
    field("номинал", inp(pv.value, (v) => (pv.value = v), { placeholder: "10к / 100н / 9,3 В" })),
    field("модель", inp(pv.model, (v) => (pv.model = v), { placeholder: "LM358 / 2N3904" })),
    field("ножек DIP", inp(pv.dipSize, (v) => (pv.dipSize = v), { type: "number", min: 4, max: 40, step: 2 })),
    field("ESP32", selectBox(Object.entries(LIB.presets).map(([k, v]) => [k, v.title]), pv.preset, (v) => (pv.preset = v))),
    field("текст метки", inp(pv.text, (v) => (pv.text = v), { placeholder: "+9,3 В" }))));
  const pal = el("div", { class: "palette" });
  for (const [k, d] of Object.entries(LIB.kinds)) pal.append(el("button", { onclick: () => startPlace(b, k) }, d.title));
  box.append(pal);

  box.append(el("h3", {}, "Выходы (точка или плашка с именем и цветом)"));
  for (const port of b.ports) box.append(portCard(b, port));
  const pn = inp(pv.portName, (v) => (pv.portName = v), { placeholder: "имя, напр. OUT1" });
  box.append(el("div", { class: "row" }, pn, el("button", { onclick: () => { pv.portName = pn.value; startPort(b); } }, "+ выход")));

  box.append(el("h3", {}, `Детали (${b.parts.length})`));
  const ul = el("ul", { class: "list small" });
  const order = Object.keys(LIB.kinds);
  for (const p of [...b.parts].sort((a, c) => order.indexOf(a.kind) - order.indexOf(c.kind) || a.id.localeCompare(c.id, "ru", { numeric: true }))) {
    ul.append(el("li", { onclick: () => select({ part: p.id }) }, el("b", {}, p.id),
      el("span", { class: "muted" }, `${partPinsText(p).replace(/-/g, "−")} ${p.value || p.model || p.text || ""}`),
      el("span", { class: "x", onclick: (e) => { e.stopPropagation(); changeBoard(() => (b.parts = b.parts.filter((x) => x !== p))); } }, "✕")));
  }
  box.append(ul);
  box.append(el("h3", {}, "Примечания (на листе сборки)"),
    textarea((b.notes || []).join("\n"), (v) => changeBoard(() => (b.notes = v.split("\n").filter((s) => s.trim())))));
  box.append(el("div", { class: "row" },
    el("button", { onclick: downloadSheet }, "⇩ SVG листа сборки"),
    el("button", { onclick: () => download(`${slug(b.id)}.board.json`, JSON.stringify(b, null, 1)) }, "⇩ JSON")));
}
function portCard(b, port) {
  const dirs = Object.entries(LIB.port_dirs).map(([k, v]) => [k, v.title]);
  return el("div", { class: "portcard" + (sel.bport === port.name ? " sel" : ""), style: `border-left-color:${portColor(port)}` },
    el("div", { class: "row" },
      inp(port.name, (v) => renameBoardPort(b, port, String(v).trim()), { title: "имя" }),
      inp(prettyHole(port.hole), (v) => { const h = normHole(v); if (!h) return alert("отверстие вида g17 или L-5"); changeBoard(() => (port.hole = h)); }, { title: "отверстие", style: "width:4em;flex:none" }),
      el("button", { class: "danger mini", title: "удалить", onclick: () => changeBoard(() => (b.ports = b.ports.filter((x) => x !== port))) }, "✕")),
    el("div", { class: "row" },
      selectBox(dirs, port.dir || "", (v) => changeBoard(() => { if (v) port.dir = v; else delete port.dir; })),
      inp(portColor(port), (v) => changeBoard(() => (port.color = v)), { type: "color", title: "цвет", style: "width:2.4em;flex:none" }),
      selectBox([["tag", "плашка"], ["dot", "точка"]], port.style || "tag", (v) => changeBoard(() => (port.style = v))),
      selectBox([["", "подпись: авто"], ["left", "← слева"], ["right", "справа →"]], port.label_side || "", (v) => changeBoard(() => { if (v) port.label_side = v; else delete port.label_side; })),
      el("label", { title: "управляющий выход: виден у экземпляра, свёрнутого в блок" },
        inp(!!port.control, (v) => changeBoard(() => { if (v) port.control = true; else delete port.control; }), { type: "checkbox" }), "упр.")),
    inp(port.note || "", (v) => changeBoard(() => { if (v) port.note = v; else delete port.note; }), { placeholder: "примечание", class: "note" }));
}
function renameBoardPort(b, port, v) {
  if (badId(v)) return alert("имя без точек, пробелов и /");
  if (b.ports.some((p) => p !== port && p.name === v)) return alert("такой выход уже есть");
  const old = port.name;
  changeBoard(() => (port.name = v));
  if (st.schematic) {  // переименовать во всех связях экземпляров этой макетки
    const ids = st.schematic.instances.filter((i) => i.board === st.ref).map((i) => i.id);
    changeSch(() => {
      for (const l of st.schematic.links) for (const k of ["from", "to"]) for (const id of ids) if (l[k] === `${id}.${old}`) l[k] = `${id}.${v}`;
    });
  }
}
function partPinsText(p) {
  if (p.kind === "dip" || p.kind === "esp32") return p.pin1 || "";
  if (p.kind === "tag") return p.at || "";
  if (Array.isArray(p.pins)) return p.pins.join(" ");
  if (p.pins) return Object.entries(p.pins).map(([k, v]) => `${k}:${v}`).join(" ");
  return "";
}
function parsePins(p, text) {
  const toks = text.split(/[\s,;]+/).filter(Boolean);
  const one = () => { const h = normHole(toks[0] || ""); if (!h) throw new Error("нужно отверстие вида e6"); return h; };
  if (p.kind === "dip" || p.kind === "esp32") { p.pin1 = one(); return; }
  if (p.kind === "tag") { p.at = one(); return; }
  if (toks.some((t) => t.includes(":"))) {
    const o = {};
    for (const t of toks) { const [k, v] = t.split(":"); const h = normHole(v || ""); if (!h) throw new Error(`плохое отверстие «${v}»`); o[k] = h; }
    p.pins = o;
  } else p.pins = toks.map((t) => { const h = normHole(t); if (!h) throw new Error(`плохое отверстие «${t}»`); return h; });
}
function inspectPart(box, b, p) {
  box.append(el("h3", {}, `${LIB.kinds[p.kind]?.title || p.kind} ${p.id}`));
  const rows = [
    field("id", inp(p.id, (v) => {
      v = String(v).trim();
      if (badId(v)) return alert("id без точек и пробелов");
      if (b.parts.some((x) => x !== p && x.id === v)) return alert("такой id уже есть");
      changeBoard(() => { p.id = v; sel = { part: v }; });
    })),
    field(["dip", "esp32"].includes(p.kind) ? "вывод 1" : p.kind === "tag" ? "отверстие" : "ножки",
      inp(partPinsText(p), (v) => { try { const q = JSON.parse(JSON.stringify(p)); parsePins(q, v); changeBoard(() => Object.assign(p, q)); } catch (e) { alert(e.message); } })),
  ];
  if (p.kind === "dip") rows.push(field("ножек", inp(p.size || 8, (v) => changeBoard(() => (p.size = v)), { type: "number", min: 4, max: 40, step: 2 })));
  if (p.kind === "esp32") {
    rows.push(field("плата", selectBox(Object.entries(LIB.presets).map(([k, v]) => [k, v.title]), p.preset, (v) => changeBoard(() => (p.preset = v)))));
    rows.push(field("правый столбец", inp(p.right_col || "", (v) => changeBoard(() => { if (/^[a-j]$/.test(v)) p.right_col = v; else delete p.right_col; }), { placeholder: "авто (зеркально)" })));
  }
  if (p.kind === "tag") rows.push(field("текст", inp(p.text, (v) => changeBoard(() => (p.text = v)))));
  else if (p.kind !== "esp32") rows.push(field("номинал", inp(p.value, (v) => changeBoard(() => { if (v) p.value = v; else delete p.value; }))));
  if (["dip", "transistor", "diode", "led"].includes(p.kind)) rows.push(field("модель", inp(p.model, (v) => changeBoard(() => { if (v) p.model = v; else delete p.model; }))));
  rows.push(field("подпись", inp(p.label, (v) => changeBoard(() => { if (v) p.label = v; else delete p.label; }), { placeholder: "напр. опора" })));
  rows.push(field("цвет", el("div", { class: "row" },
    inp(p.color || "#263040", (v) => changeBoard(() => (p.color = v)), { type: "color" }),
    el("button", { class: "mini", onclick: () => changeBoard(() => delete p.color) }, "сброс"))));
  box.append(el("div", { class: "grid" }, rows));
  box.append(el("p", { class: "muted" }, {
    dip: "Вывод 1 в a–e — выемка вверху, ножки идут вниз; в f–j — корпус повёрнут на 180°.",
    esp32: "Левые выводы (EN…VIN) идут вниз от вывода 1, правые — в правом столбце с того же ряда.",
    transistor: "Формат: C:d3 B:d4 E:d5", source: "Первая ножка — плюс.",
  }[p.kind] || "Формат: b1 b5 (шины: L+3, L-3, R+3, R-3)"));
  box.append(el("div", { class: "row" },
    el("button", { onclick: () => startPlace(b, p.kind, p) }, "Переставить кликами"),
    el("button", { onclick: () => { const q = JSON.parse(JSON.stringify(p)); q.id = nextId(LIB.kinds[p.kind]?.prefix || "X", b.parts.map((x) => x.id)); changeBoard(() => b.parts.push(q)); select({ part: q.id }); startPlace(b, q.kind, q); } }, "Копия"),
    el("button", { class: "danger", onclick: () => { changeBoard(() => (b.parts = b.parts.filter((x) => x !== p))); select({}); } }, "Удалить"),
    el("button", { onclick: () => select({}) }, "← к макетке")));
}

// ------------------------------------------------------------------ инструменты
function select(s) {
  sel = s || {};
  if (tool.type !== "select" && tool.type !== "connect") setTool({ type: "select" });
  renderLeft(); renderInspector(); decorate();
  window.dispatchEvent(new CustomEvent("bb:select", { detail: { mode: st.mode, ref: st.ref, sel } }));
}
function startPlace(b, kind, existing = null) {
  const id = existing ? existing.id : nextId(LIB.kinds[kind]?.prefix || "X", b.parts.map((p) => p.id));
  let need = ["dip", "esp32", "tag"].includes(kind) ? 1 : LIB.kinds[kind]?.pins || 2;
  let pinNames = ["dip", "esp32"].includes(kind) ? ["1"] : LIB.pin_names[kind] || [];
  if (existing?.pins && !Array.isArray(existing.pins)) { pinNames = Object.keys(existing.pins); need = pinNames.length; }
  setTool({ type: "place", kind, id, need, pinNames, picked: [], existing: existing ? existing.id : null });
}
function startPort(b) {
  const name = (pv.portName || "").trim() || nextId("OUT", b.ports.map((p) => p.name));
  if (badId(name)) return alert("имя без точек, пробелов и /");
  if (b.ports.some((p) => p.name === name)) return alert("такой выход уже есть");
  setTool({ type: "port", name, picked: [] });
}
function onHole(hole) {
  const b = curBoard(); if (!b) return;
  if (tool.type === "port") {
    const name = tool.name;
    changeBoard(() => b.ports.push({ name, hole, dir: "out" }));
    pv.portName = ""; setTool({ type: "select" }); select({ bport: name });
    return;
  }
  if (tool.type !== "place") return;
  tool.picked.push(hole);
  if (tool.picked.length < tool.need) return setTool(tool);
  const t = tool;
  changeBoard(() => {
    let p = t.existing ? b.parts.find((x) => x.id === t.existing) : null;
    if (!p) {
      p = { id: t.id, kind: t.kind };
      if (t.kind === "dip") { p.size = +pv.dipSize || 8; if (pv.model) p.model = pv.model; }
      else if (t.kind === "esp32") p.preset = pv.preset;
      else if (t.kind === "tag") p.text = pv.text || "метка";
      else {
        if (pv.value && ["resistor", "capacitor", "pot", "source"].includes(t.kind)) p.value = pv.value;
        if (pv.model && ["transistor", "diode", "led"].includes(t.kind)) p.model = pv.model;
      }
      b.parts.push(p);
    }
    if (t.kind === "dip" || t.kind === "esp32") p.pin1 = t.picked[0];
    else if (t.kind === "tag") p.at = t.picked[0];
    else if (t.kind === "transistor") p.pins = Object.fromEntries(t.pinNames.map((n, i) => [n, t.picked[i]]));
    else p.pins = t.picked.slice();
  });
  if (!t.existing) startPlace(b, t.kind);  // можно сразу ставить следующую такую же
  else { setTool({ type: "select" }); select({ part: t.existing }); }
}
function onPort(ep) {
  if (st.mode === "board") return select({ bport: ep.slice(ep.indexOf(".") + 1) });
  if (tool.type !== "connect") return select({ port: ep });
  if (!tool.first) return setTool({ type: "connect", first: ep });
  if (tool.first === ep) return;
  const a = tool.first;
  if (st.schematic.links.some((l) => (l.from === a && l.to === ep) || (l.from === ep && l.to === a))) return setTool({ type: "connect" });
  changeSch(() => st.schematic.links.push({ from: a, to: ep }));
  setTool({ type: "connect" });
}

// ------------------------------------------------------------------ мышь
function svgPoint(evt) {
  const svg = $("#canvas svg"); const pt = svg.createSVGPoint(); pt.x = evt.clientX; pt.y = evt.clientY;
  return pt.matrixTransform(svg.getScreenCTM().inverse());
}
let drag = null;
function setupCanvas() {
  const wrap = $("#canvasWrap");
  wrap.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = wrap.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    const s2 = Math.min(6, Math.max(0.1, view.s * Math.exp(-e.deltaY * 0.0015)));
    view.tx = mx - (mx - view.tx) * (s2 / view.s); view.ty = my - (my - view.ty) * (s2 / view.s); view.s = s2; applyView();
  }, { passive: false });
  wrap.addEventListener("mousedown", (e) => {
    const t = e.target;
    if (e.button === 0 && st.mode === "schematic" && t.classList.contains("inst-bg") && tool.type === "select") {
      drag = { kind: "inst", id: t.dataset.i, g: t.closest(".inst"), start: svgPoint(e), dx: 0, dy: 0, moved: false }; return;
    }
    if (e.button === 1 || (e.button === 0 && !t.closest(".hole,.part,.port"))) {
      drag = { kind: "pan", x: e.clientX, y: e.clientY, tx: view.tx, ty: view.ty, moved: false, onBg: t.classList.contains("inst-bg") ? t.dataset.i : null };
    }
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    if (drag.kind === "pan") {
      view.tx = drag.tx + e.clientX - drag.x; view.ty = drag.ty + e.clientY - drag.y;
      if (Math.abs(e.clientX - drag.x) + Math.abs(e.clientY - drag.y) > 3) drag.moved = true;
      applyView();
    } else {
      const p = svgPoint(e); drag.dx = p.x - drag.start.x; drag.dy = p.y - drag.start.y;
      if (Math.abs(drag.dx) + Math.abs(drag.dy) > 2) drag.moved = true;
      drag.g.setAttribute("transform", `translate(${drag.dx} ${drag.dy})`);
    }
  });
  window.addEventListener("mouseup", () => {
    if (!drag) return;
    const d = drag; drag = null;
    if (d.kind === "inst") {
      const i = inst(d.id);
      if (d.moved && i) { const sn = (v) => Math.round(v / 9) * 9; changeSch(() => (i.position = [sn(i.position[0] + d.dx), sn(i.position[1] + d.dy)])); }
      select({ inst: d.id });
    } else if (!d.moved && tool.type === "select") { select({}); highlight(); }
  });
  wrap.addEventListener("click", (e) => {
    const t = e.target;
    const hole = t.closest(".hole");
    if (hole) {
      if (st.mode === "board" && (tool.type === "place" || tool.type === "port")) return onHole(hole.dataset.h);
      highlight({ net: hole.dataset.net });
      $("#statusHover").textContent = `${hole.dataset.i}:${prettyHole(hole.dataset.h)} — цепь ${hole.dataset.net || "—"} (подсвечена)`;
      if (st.mode === "schematic" && sel.inst !== hole.dataset.i) select({ inst: hole.dataset.i });
      return;
    }
    const port = t.closest(".port[data-port]");
    if (port) return onPort(port.dataset.port);
    if (tool.type !== "select") return;
    const part = t.closest(".part");
    if (part && st.mode === "board") return select({ part: part.dataset.p });
    if (part && st.mode === "schematic") return select({ inst: part.dataset.i });
  });
  wrap.addEventListener("dblclick", (e) => {
    const g = e.target.closest(".inst");
    if (st.mode === "schematic" && g) openBoard(inst(g.dataset.i)?.board);
  });
  wrap.addEventListener("mouseover", (e) => {
    const port = e.target.closest(".port[data-port]");
    if (port) {
      const peers = (port.dataset.peers || "").split(" ").filter(Boolean);
      highlight({ ports: [port.dataset.port, ...peers], net: port.dataset.net });
      $("#statusHover").textContent = `${port.dataset.port}${peers.length ? " ⇄ " + peers.join(", ") : " — не подключён"}`;
      return;
    }
    const hole = e.target.closest(".hole");
    if (hole) $("#statusHover").textContent = `${hole.dataset.i}:${prettyHole(hole.dataset.h)} — цепь ${hole.dataset.net || "—"}`;
  });
  wrap.addEventListener("mouseout", (e) => { if (e.target.closest(".port[data-port]")) highlight(); });
}

// ------------------------------------------------------------------ экспорт
async function downloadSheet() {
  const b = curBoard(); if (!b) return;
  const r = await api("/api/render", { mode: "sheet", board: b, panels: "classic" });
  download(`${slug(b.id)}.svg`, r.svg, "image/svg+xml");
}
const ctx = () => (st.mode === "board" ? { board: curBoard() } : { schematic: st.schematic, boards: st.boards });
async function downloadView() {
  const r = st.mode === "board" ? await api("/api/render", { mode: "sheet", board: curBoard(), panels: "single" })
    : await api("/api/render", { mode: "schematic", schematic: st.schematic, boards: st.boards });
  download(`${slug(st.mode === "board" ? curBoard().id : st.schematic.name)}.svg`, r.svg, "image/svg+xml");
}

// ------------------------------------------------------------------ запуск
async function init() {
  LIB = await api("/api/library");
  try {
    const s = JSON.parse(localStorage.getItem("bb2.state") || "null");
    if (s) Object.assign(st, { schematic: s.schematic, schPath: s.schPath || "", boards: s.boards || {}, dirty: new Set(s.dirty || []), mode: s.mode || "schematic", ref: s.ref });
    fixSel();
  } catch { /* пусто */ }
  $("#btnNewSch").onclick = newSchematic;
  $("#btnNewBoard").onclick = newBoard;
  $("#btnSave").onclick = saveAll;
  $("#btnBack").onclick = backToSchematic;
  $("#btnSheet").onclick = downloadSheet;
  $("#btnSvg").onclick = downloadView;
  $("#btnSpice").onclick = async () => download("schematic.cir", await api("/api/spice", ctx()), "text/plain");
  $("#btnUndo").onclick = undo; $("#btnRedo").onclick = redo; $("#btnFit").onclick = fit;
  $("#btnDir").onclick = async () => { try { await api("/api/dir", { dir: $("#dirInput").value }); loadFiles(); } catch (e) { alert(e.message); } };
  $("#btnConnect").onclick = () => setTool(tool.type === "connect" ? { type: "select" } : { type: "connect" });
  $("#btnLinkAdd").onclick = () => { const a = $("#linkFrom").value, z = $("#linkTo").value; if (a && z && a !== z) changeSch(() => st.schematic.links.push({ from: a, to: z })); };
  $("#groundSel").onchange = (e) => changeSch(() => (st.schematic.ground = e.target.value ? [e.target.value] : []));
  $("#statusReport").onclick = () => { const b = $("#reportBox"); b.hidden = !b.hidden; };
  window.addEventListener("beforeunload", (e) => { if (st.dirty.size) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("keydown", (e) => {
    const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
    const k = e.key.toLowerCase();
    if ((e.ctrlKey || e.metaKey) && k === "s") { e.preventDefault(); saveAll(); return; }
    if (typing) return;
    if ((e.ctrlKey || e.metaKey) && k === "z") { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
    if ((e.ctrlKey || e.metaKey) && k === "y") { e.preventDefault(); redo(); return; }
    if (e.key === "Escape") { setTool({ type: "select" }); highlight(); return; }
    if (st.mode === "schematic" && sel.inst && k === "r") { const i = inst(sel.inst); changeSch(() => (i.rotation = (i.rotation + (e.shiftKey ? 270 : 90)) % 360)); }
    if (e.key === "Delete" || e.key === "Backspace") {
      if (st.mode === "board" && sel.part) { const b = curBoard(), pid = sel.part; changeBoard(() => (b.parts = b.parts.filter((x) => x.id !== pid))); select({}); }
      else if (st.mode === "board" && sel.bport) { const b = curBoard(), n = sel.bport; changeBoard(() => (b.ports = b.ports.filter((x) => x.name !== n))); select({}); }
      else if (st.mode === "schematic" && sel.link !== undefined) { const n = sel.link; changeSch(() => st.schematic.links.splice(n, 1)); select({}); }
      else if (st.mode === "schematic" && sel.inst) deleteInstance(inst(sel.inst));
    }
  });
  setupCanvas(); setTool({ type: "select" }); refresh(); loadFiles(); setTimeout(fit, 250);
}
init().catch((e) => { document.body.innerHTML = `<p style="padding:20px;color:#b00020">Не удалось запустить: ${e.message}</p>`; });

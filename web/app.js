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
  for (const k of kids.flat(Infinity)) if (k !== null && k !== undefined && k !== false) e.append(k.nodeType ? k : String(k));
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
  variant: null,         // какой вариант этой макетки правится (null — базовая)
  eff: null,             // макетка с применённым вариантом (её и правим в режиме варианта)
  fromInst: null,        // из какого экземпляра открыта макетка
  files: [],
  dirs: [],              // свои папки (и пустые)
  curDir: "",            // последняя выбранная папка: туда предлагаются новые файлы
};
let sel = {};            // {inst} | {port} | {link} | {part} | {bport}
let tool = { type: "select" };  // select | place | port | connect
let undoStack = [], redoStack = [];
let view = { s: 1, tx: 20, ty: 20 };
let lastViewBox = null;
let pv = { value: "", model: "", text: "", portName: "", dipSize: 8, preset: "esp32_devkit_30", byKind: {} };
// что задаётся у новой детали до установки: поле, подпись, подсказка, быстрые значения
const NEW_PART_FIELDS = {
  resistor: ["value", "сопротивление", "10к", ["100", "1к", "4,7к", "10к", "47к", "100к", "1М"]],
  pot: ["value", "сопротивление", "10к", ["1к", "10к", "100к"]],
  capacitor: ["value", "ёмкость", "100н", ["10н", "100н", "1мк", "10мк", "100мк"]],
  source: ["value", "напряжение", "9,3 В", ["3,3 В", "5 В", "9 В"]],
  diode: ["model", "модель", "1N4148", ["1N4148", "1N4007"]],
  led: ["model", "цвет / модель", "красный", ["красный", "зелёный"]],
  transistor: ["model", "модель", "2N3904", ["2N3904", "2N3906", "BC547"]],
  dip: ["model", "модель", "LM358", ["LM358", "TL072", "LM393"]],
};
const newPartVal = (kind) => (pv.byKind[kind] = pv.byKind[kind] || {});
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
const EX = "@examples/";                       // примеры из репозитория: только чтение
const isEx = (p) => String(p || "").startsWith(EX);
const openPath = () => (st.schematic ? st.schPath : st.mode === "board" ? st.ref : "");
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
const curBoard = () => (st.mode === "board" ? (st.variant ? st.eff : st.boards[st.ref]) : null);
const baseBoard = () => (st.mode === "board" ? st.boards[st.ref] : null);
const inst = (id) => st.schematic?.instances.find((i) => i.id === id);
const boardOf = (i) => {
  const b = i ? st.boards[i.board] : null;
  if (!b || !i.variant || !findVariant(b, i.variant)) return b;
  return applyVariant(b, i.variant);
};

// ---- варианты макетки: хранят только отличия от базовой (см. FORMAT.md)
const findVariant = (b, vid) => (b?.variants || []).find((v) => v.id === vid) || null;
const clone = (o) => JSON.parse(JSON.stringify(o));
function applyVariant(b, vid) {
  const v = findVariant(b, vid);
  const out = clone(b); delete out.variants;
  if (!v) return out;
  for (const [key, idk] of [["parts", "id"], ["ports", "name"]]) {
    const patch = v[key] || {}, seen = new Set(), items = [];
    for (const it of out[key] || []) {
      const k = it[idk];
      if (k in patch) { seen.add(k); if (patch[k]) items.push(clone(patch[k])); } else items.push(it);
    }
    for (const [k, it] of Object.entries(patch)) if (!seen.has(k) && it) items.push(clone(it));
    out[key] = items;
  }
  out.variant = vid;
  out.title = `${b.title || b.id} · ${v.title || vid}`;
  return out;
}
function variantDiff(base, eff) {
  const out = {};
  for (const [key, idk] of [["parts", "id"], ["ports", "name"]]) {
    const b = Object.fromEntries((base[key] || []).map((x) => [x[idk], x]));
    const e = Object.fromEntries((eff[key] || []).map((x) => [x[idk], x]));
    const d = {};
    for (const [k, v] of Object.entries(e)) if (JSON.stringify(b[k]) !== JSON.stringify(v)) d[k] = clone(v);
    for (const k of Object.keys(b)) if (!(k in e)) d[k] = null;
    out[key] = d;
  }
  return out;
}
function syncVariant() {  // правки в st.eff -> отличия в варианте базовой макетки
  const base = st.boards[st.ref], v = findVariant(base, st.variant);
  if (!v) return;
  const d = variantDiff(base, st.eff);
  v.parts = d.parts; v.ports = d.ports;
}
function setVariant(vid) {
  st.variant = vid || null;
  st.eff = st.variant ? applyVariant(st.boards[st.ref], st.variant) : null;
  sel = {}; persist(); refresh();
}

// ---- связи: одиночная {from, to} или множественная {name, ends: [...]}
const isMulti = (l) => Array.isArray(l.ends);
const linkEnds = (l) => (isMulti(l) ? l.ends.filter(Boolean) : [l.from, l.to].filter(Boolean));
const linkTitle = (l) => (isMulti(l) ? `${l.name || "связь"} (${l.ends.length}): ${l.ends.join(", ")}` : `${l.from} ⇄ ${l.to}`);
function mapEnds(fn) {  // переименовать/убрать концы во всех связях; fn(ep) -> ep | null
  const out = [];
  for (const l of st.schematic.links) {
    if (isMulti(l)) { l.ends = l.ends.map(fn).filter(Boolean); if (l.ends.length) out.push(l); }
    else { const a = fn(l.from), z = fn(l.to); if (a && z) { l.from = a; l.to = z; out.push(l); } }
  }
  st.schematic.links = out;
  st.schematic.ground = (st.schematic.ground || []).map(fn).filter(Boolean);
}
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
const changeBoard = (fn) => change(() => { fn(); if (st.variant) syncVariant(); }, { ref: st.ref });
const changeSch = (fn) => change(fn, { sch: true });
function restore(s) {
  const o = JSON.parse(s); st.schematic = o.schematic; st.boards = o.boards;
  if (st.variant && st.boards[st.ref] && findVariant(st.boards[st.ref], st.variant)) st.eff = applyVariant(st.boards[st.ref], st.variant);
  else { st.variant = null; st.eff = null; }
  fixSel(); persist(); refresh();
}
function undo() { if (undoStack.length) { redoStack.push(snap()); restore(undoStack.pop()); } }
function redo() { if (redoStack.length) { undoStack.push(snap()); restore(redoStack.pop()); } }
function persist() {
  localStorage.setItem("bb2.state", JSON.stringify({ schematic: st.schematic, schPath: st.schPath, boards: st.boards,
    dirty: [...st.dirty], mode: st.mode, ref: st.ref, variant: st.variant, fromInst: st.fromInst }));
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
  renderTop(); renderLeft(); renderInspector(); renderLayerBar();
  clearTimeout(renderTimer); renderTimer = setTimeout(renderCanvas, 25);
}
async function renderCanvas() {
  const seq = ++renderSeq;
  let res;
  try {
    if (st.mode === "board") res = await api("/api/render", { mode: "board", board: curBoard(), rotation: boardRot() });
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
  applyLayer();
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
  const was = tool ? `${tool.type}:${tool.kind || ""}:${tool.id || ""}:${(tool.picked || []).length}` : "";
  tool = t;
  document.body.dataset.tool = t.type;
  let text = "";
  if (t.type === "place") {
    const i = t.picked.length;
    const f = NEW_PART_FIELDS[t.kind], nv = pv.byKind[t.kind] || {};
    const val = t.existing ? "" : f && nv[f[0]] ? ` (${nv[f[0]]})` : t.kind === "tag" && pv.text ? ` (${pv.text})` : "";
    text = `${LIB.kinds[t.kind]?.title || t.kind} ${t.id}${val}: кликните отверстие для ножки ${t.pinNames[i] || i + 1} (${i + 1} из ${t.need}). Esc — закончить.`;
  } else if (t.type === "port") text = `Выход «${t.name}»: кликните отверстие. Esc — отмена.`;
  else if (t.type === "connect") text = t.first ? `От ${t.first}: кликните второй выход. Esc — отмена.` : "Кликните первый выход, затем второй. Esc — выйти из режима.";
  $("#hint").textContent = text; $("#hint").style.display = text ? "block" : "none";
  $("#btnConnect")?.classList.toggle("on", t.type === "connect");
  decorate();
  // карточка новой детали в правой панели следует за режимом установки
  const now = `${t.type}:${t.kind || ""}:${t.id || ""}:${(t.picked || []).length}`;
  if (st.mode === "board" && was !== now && (was.startsWith("place") || t.type === "place") && typeof LIB !== "undefined" && LIB.kinds) renderInspector();
}

// ------------------------------------------------------------------ верхняя панель
function renderTop() {
  const d = st.dirty.size;
  const vt = st.variant ? findVariant(baseBoard(), st.variant)?.title || st.variant : "";
  $("#docTitle").textContent = st.mode === "board"
    ? `Макетка: ${baseBoard()?.title || st.ref}${vt ? " [вариант: " + vt + "]" : ""}  ·  ${boardFilePath(st.ref)}`
    : st.schematic ? `Схема: ${st.schematic.name || "без имени"}  ·  ${st.schPath || "не сохранена"}` : "";
  $("#btnSave").textContent = d ? `Сохранить (${d})` : "Сохранить";
  $("#btnBack").hidden = !(st.mode === "board" && st.schematic);
  $("#btnSheet").hidden = st.mode !== "board";
  const sa = $("#btnSaveAs"); if (sa) sa.hidden = st.mode !== "board";
}
// ------------------------------------------------------------------ левая панель
async function loadFiles() {
  try {
    const r = await api("/api/files");
    st.files = r.files; st.dirs = r.dirs || []; $("#dirInput").value = r.dir;
  } catch (e) { st.files = []; st.dirs = []; }
  renderLeft();
}
const baseName = (p) => p.split("/").pop();
function fileLi(f, depth) {
  const isOpen = f.kind === "schematic" ? f.path === st.schPath : st.mode === "board" && boardFilePath(st.ref) === f.path;
  const li = el("li", { class: (isOpen ? "sel" : "") + (isEx(f.path) ? " example" : ""), title: f.path, onclick: () => openFile(f.path),
    style: depth ? `padding-left:${6 + depth * 14}px` : undefined },
    el("span", { class: "fname" }, isEx(f.path) ? f.path.slice(EX.length) : depth >= 0 && !isEx(f.path) ? baseName(f.path) : f.path), el("span", { class: "muted" }, f.title));
  const acts = el("span", { class: "acts" });
  if (f.kind === "board" && st.schematic) acts.append(el("button", { class: "mini", title: isEx(f.path) ? "скопировать пример в мои проекты и добавить экземпляр в схему" : "добавить экземпляр в схему", onclick: (e) => { e.stopPropagation(); addInstance(f.path); } }, "+ в схему"));
  if (!isEx(f.path)) {
    acts.append(el("button", { class: "mini", title: "переименовать или перенести (ссылки в схемах обновятся). Файл можно и перетащить на папку", onclick: (e) => { e.stopPropagation(); renameFile(f.path, f.kind); } }, "✎"));
    li.draggable = true;
    li.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/bb-path", f.path); e.dataTransfer.effectAllowed = "move"; });
  }
  if (acts.childNodes.length) li.append(acts);
  return li;
}
// перетаскивание файла/папки на папку (или на «Мои проекты» — в корень)
function dropTarget(li, dir) {
  li.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("text/bb-path")) { e.preventDefault(); li.classList.add("drop"); } });
  li.addEventListener("dragleave", () => li.classList.remove("drop"));
  li.addEventListener("drop", (e) => {
    e.preventDefault(); li.classList.remove("drop");
    const from = e.dataTransfer.getData("text/bb-path");
    if (!from || dirname(from) === dir || from === dir || dir.startsWith(from + "/")) return;
    applyRename(from, joinPath(dir, baseName(from)));
  });
}
function renderTree(fl, own) {
  const dirs = new Set(st.dirs);
  for (const f of own) { let d = dirname(f.path); while (d) { dirs.add(d); d = dirname(d); } }
  const open = JSON.parse(localStorage.getItem("bb.left.dirs") || "{}");
  const byName = (a, b) => a.localeCompare(b, "ru");
  const countIn = (d) => own.filter((f) => f.path.startsWith(d + "/")).length;
  const walk = (dir, depth) => {
    const subs = [...dirs].filter((d) => dirname(d) === dir).sort(byName);
    for (const d of subs) {
      const closed = open[d] === false, n = countIn(d), empty = !n && ![...dirs].some((x) => x.startsWith(d + "/"));
      const li = el("li", { class: "dir" + (closed ? " collapsed" : "") + (st.curDir === d ? " cur" : ""), title: d, style: `padding-left:${6 + depth * 14}px`,
        onclick: () => { open[d] = closed; localStorage.setItem("bb.left.dirs", JSON.stringify(open)); st.curDir = d; renderLeft(); } },
        el("span", { class: "fname" }, baseName(d)), el("span", { class: "count" }, n ? String(n) : ""),
        el("span", { class: "acts" },
          el("button", { class: "mini", title: "новая папка внутри", onclick: (e) => { e.stopPropagation(); newFolder(d); } }, "+"),
          el("button", { class: "mini", title: "переименовать или перенести папку (ссылки в схемах обновятся)", onclick: (e) => { e.stopPropagation(); renameFile(d, "dir"); } }, "✎"),
          empty ? el("button", { class: "mini", title: "удалить пустую папку", onclick: (e) => { e.stopPropagation(); removeFolder(d); } }, "✕") : null));
      li.draggable = true;
      li.addEventListener("dragstart", (e) => { e.stopPropagation(); e.dataTransfer.setData("text/bb-path", d); e.dataTransfer.effectAllowed = "move"; });
      dropTarget(li, d);
      fl.append(li);
      if (!closed) walk(d, depth + 1);
    }
    const files = own.filter((f) => dirname(f.path) === dir);
    for (const k of ["schematic", "board"]) for (const f of files.filter((x) => x.kind === k).sort((a, b) => byName(a.path, b.path))) fl.append(fileLi(f, depth));
  };
  walk("", 0);
}
async function newFolder(parent = "") {
  const name = prompt(parent ? `Новая папка в ${parent}:` : "Новая папка (можно с вложенными: проект/макетки):", "");
  if (!name || !name.trim()) return;
  try { const r = await api("/api/mkdir", { path: joinPath(parent, name.trim()) }); st.curDir = r.path; await loadFiles(); }
  catch (e) { alert("Не создалась: " + e.message); }
}
async function removeFolder(d) {
  try { await api("/api/rmdir", { path: d }); if (st.curDir === d) st.curDir = dirname(d); await loadFiles(); }
  catch (e) { alert("Не удалилась: " + e.message); }
}
function renderLeft() {
  const fl = $("#fileList"); fl.innerHTML = "";
  const own = st.files.filter((x) => !isEx(x.path)), ex = st.files.filter((x) => isEx(x.path));
  // группы сворачиваются кликом по заголовку; примеры свёрнуты, пока есть свои файлы
  const fold = JSON.parse(localStorage.getItem("bb.left.groups") || "{}");
  const isClosed = (key) => (key in fold ? fold[key] : key === "examples" && own.length > 0);
  const groupLi = (key, title, count, extra = []) => {
    const closed = isClosed(key);
    return el("li", { class: "group fgroup" + (closed ? " collapsed" : ""), title: "свернуть / развернуть",
      onclick: () => { fold[key] = !closed; localStorage.setItem("bb.left.groups", JSON.stringify(fold)); renderLeft(); } },
      title, el("span", { class: "count" }, String(count)), ...extra);
  };
  // ---- свои файлы: дерево папок
  const rootLi = groupLi("own", "Мои проекты", own.length, [el("span", { class: "acts" },
    el("button", { class: "mini", title: "новая папка" + (st.curDir ? ` (в ${st.curDir})` : ""), onclick: (e) => { e.stopPropagation(); newFolder(st.curDir); } }, "+ папка"))]);
  dropTarget(rootLi, "");
  fl.append(rootLi);
  if (!own.length && !st.dirs.length) fl.append(el("li", { class: "muted empty" }, "Своих файлов пока нет: создайте схему или макетку кнопками сверху, или откройте пример и нажмите «Копировать в мои проекты»."));
  if (!isClosed("own")) renderTree(fl, own);
  // ---- примеры: плоский список
  const exList = [...ex.filter((x) => x.kind === "schematic"), ...ex.filter((x) => x.kind === "board")];
  if (exList.length) {
    fl.append(groupLi("examples", "Примеры (только чтение)", exList.length));
    if (!isClosed("examples")) for (const f of exList) fl.append(fileLi(f, 0));
  }
  const sch = $("#schPanel"); sch.hidden = !st.schematic;
  if (!st.schematic) return;
  const il = $("#instList"); il.innerHTML = "";
  for (const i of st.schematic.instances) {
    const b = boardOf(i);
    il.append(el("li", { class: sel.inst === i.id ? "sel" : "", onclick: () => select({ inst: i.id }), ondblclick: () => openBoard(i.board, i.variant, i.id) },
      el("b", {}, i.id), el("span", { class: "muted" }, `${b?.title || "⚠ нет файла " + i.board}${i.view && i.view !== "full" ? " · " + viewName(i.view) : ""}`)));
  }
  const ll = $("#linkList"); ll.innerHTML = "";
  st.schematic.links.forEach((l, n) => {
    ll.append(el("li", { class: (sel.link === n ? "sel" : "") + (isMulti(l) ? " multi" : ""), title: linkTitle(l), onclick: () => select({ link: n }),
      onmouseenter: () => highlight({ ports: linkEnds(l) }), onmouseleave: () => highlight() },
      isMulti(l) ? el("span", {}, el("b", {}, "⇶ " + (l.name || "связь")), ` ×${l.ends.length}`) : `${l.from} ⇄ ${l.to}`, el("span", { class: "x", title: "удалить", onclick: (e) => { e.stopPropagation(); changeSch(() => st.schematic.links.splice(n, 1)); sel = {}; } }, "✕")));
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
    undoStack = []; redoStack = []; st.dirty = new Set(); st.layer = null;
    if (r.kind === "schematic") {
      st.schematic = r.data; st.schPath = r.path; st.boards = r.boards; st.mode = "schematic"; st.ref = null;
      if (r.errors?.length) alert(r.errors.join("\n"));
    } else {
      st.schematic = null; st.schPath = ""; st.boards = { [r.path]: r.data }; st.mode = "board"; st.ref = r.path;
    }
    persist(); resetView(); refresh();
  } catch (e) { alert("Не открылся файл: " + e.message); }
}
// пример -> своя копия в папке проектов (ничего не перезаписывается; та же копия переиспользуется)
async function copyOpenExample(ask = true) {
  const path = openPath();
  if (!isEx(path)) return true;
  if (ask && !confirm("Это пример из репозитория — он только для чтения.\nСкопировать его в ваши проекты и продолжить работу с копией?")) return false;
  let r;
  try { r = await api("/api/examples/copy", { path }); } catch (e) { alert("Не скопировалось: " + e.message); return false; }
  if (st.schematic) st.schPath = r.path;
  else {
    const old = st.ref, b = st.boards[old], dirty = st.dirty.has(old);
    delete st.boards[old]; st.dirty.delete(old);
    st.ref = r.path; st.boards[r.path] = b; if (dirty) st.dirty.add(r.path);
  }
  persist(); await loadFiles(); refresh();
  $("#savedAs").textContent = "скопировано в " + r.path;
  return true;
}
// переименование / перенос файла; сервер сам обновляет ссылки на макетку во всех схемах
// переименование / перенос файла или папки; сервер сам обновляет ссылки на макетки во всех схемах
async function renameFile(path, kind) {
  if (isEx(path)) return;
  const suf = kind === "board" ? ".board.json" : kind === "schematic" ? ".schematic.json" : kind === "dir" ? "" : ".json";
  const cur = suf && path.endsWith(suf) ? path.slice(0, -suf.length) : path;
  const what = kind === "dir" ? "папки" : "файла";
  let to = prompt(`Новое имя ${what} (можно с папкой, например ${kind === "dir" ? "проекты/" : "boards/"}${baseName(cur)}).` + (suf ? `\nОкончание ${suf} добавится само.` : ""), cur);
  if (to === null) return;
  to = to.trim().replace(/^\/+|\/+$/g, "");
  if (!to || to === cur || to === path) return;
  return applyRename(path, to);
}
async function applyRename(path, to) {
  if (st.dirty.size) {
    if (!confirm("Есть несохранённые изменения. Сохранить их и перенести?")) return;
    await saveAll(); if (st.dirty.size) return;
  }
  let r;
  try { r = await api("/api/rename", { from: path, to }); } catch (e) { alert("Не перенеслось: " + e.message); return; }
  const mapP = (p) => (p === path ? r.path : p && p.startsWith(path + "/") ? r.path + p.slice(path.length) : p);
  if (st.curDir === path || st.curDir.startsWith(path + "/")) st.curDir = mapP(st.curDir);
  // открытое в редакторе — на новое место
  undoStack = []; redoStack = [];
  if (st.schematic && st.schPath) {
    const wasRef = st.mode === "board" ? boardFilePath(st.ref) : null;
    try {
      const o = await api("/api/file?path=" + encodeURIComponent(mapP(st.schPath)));
      st.schematic = o.data; st.schPath = o.path; st.boards = o.boards;
      if (st.mode === "board") {
        st.ref = relPath(dirname(st.schPath), mapP(wasRef));
        if (!st.boards[st.ref]) backToSchematic();
      }
    } catch (e) { alert("Перенесено, но схема не перечиталась: " + e.message); }
  } else if (st.mode === "board" && st.ref && mapP(st.ref) !== st.ref) {
    const nr = mapP(st.ref); st.boards = { [nr]: st.boards[st.ref] }; st.ref = nr;
  }
  persist(); await loadFiles(); refresh();
  $("#savedAs").textContent = `перенесено в ${r.path}` + (r.updated?.length ? ` · обновлены ссылки в схемах: ${r.updated.length}` : "");
}
async function addInstance(filePath) {
  if (isEx(st.schPath) && !(await copyOpenExample())) return;
  if (isEx(filePath)) {
    try { filePath = (await api("/api/examples/copy", { path: filePath, dir: dirname(st.schPath) })).path; await loadFiles(); }
    catch (e) { return alert("Не скопировалось: " + e.message); }
  }
  const ref = relPath(dirname(st.schPath), filePath);
  if (!st.boards[ref]) {
    try { st.boards[ref] = (await api("/api/file?path=" + encodeURIComponent(filePath))).data; }
    catch (e) { return alert(e.message); }
  }
  const b = st.boards[ref];
  const base = (b.id || "B").replace(/[^A-Za-zА-Яа-я]/g, "").slice(0, 3).toUpperCase() || "B";
  const id = nextId(base, st.schematic.instances.map((i) => i.id));
  changeSch(() => st.schematic.instances.push({ id, board: ref, position: freeSpot(), rotation: b.orientation || 0, view: "full" }));
  select({ inst: id }); setTimeout(fit, 150);
}
function freeSpot() {
  let x = 0;
  for (const s of $("#canvas").querySelectorAll(".inst-bg")) { const b = s.getBBox(); x = Math.max(x, b.x + b.width + 160); }
  return [Math.round(x / 9) * 9, 0];
}
// поворот макетки в редакторе: как у экземпляра, из которого её открыли, иначе — её ориентация
function fromInstance() { const i = st.fromInst && st.schematic && inst(st.fromInst); return i && i.board === st.ref ? i : null; }
function boardRot() { const i = fromInstance(); return i ? i.rotation || 0 : baseBoard()?.orientation || 0; }
function rotateBoard(delta) {
  const b = baseBoard(); if (!b) return;
  const r = (boardRot() + delta + 360) % 360, i = fromInstance();
  change(() => { if (r) b.orientation = r; else delete b.orientation; if (i) i.rotation = r; }, { ref: st.ref, sch: !!i });
  setTimeout(fit, 150);
}
function openBoard(ref, variant = null, fromInst = null) {
  if (!st.boards[ref]) return alert("Нет файла макетки " + ref);
  st.mode = "board"; st.ref = ref; st.fromInst = fromInst; st.layer = null;
  st.variant = variant && findVariant(st.boards[ref], variant) ? variant : null;
  st.eff = st.variant ? applyVariant(st.boards[ref], st.variant) : null;
  persist(); resetView(); refresh();
}
function backToSchematic() { st.mode = "schematic"; st.ref = null; st.variant = null; st.eff = null; persist(); resetView(); refresh(); }
async function saveAll() {
  if (isEx(openPath()) && !(await copyOpenExample())) return;
  try {
    if (st.schematic && (!st.schPath || st.dirty.has("#schematic"))) {
      if (!st.schPath) {
        const p = prompt("Сохранить схему в папку проектов как:", joinPath(st.curDir || "", slug(st.schematic.name) + ".schematic.json"));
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
// «Сохранить как»: то, что сейчас на экране (базовая или вариант), уходит в новый файл;
// исходная макетка возвращается к сохранённому виду, экземпляр можно переключить на новую.
async function saveBoardAs({ detach = false } = {}) {
  if (isEx(openPath()) && !(await copyOpenExample())) return;
  const base = baseBoard(); if (!base) return;
  const cur = clone(curBoard()); delete cur.variant;
  const stem = slug((st.variant ? `${base.id}_${st.variant}` : `${base.id}_2`));
  const dir = dirname(boardFilePath(st.ref));
  let path = prompt(detach ? "Выделить вариант в отдельную макетку. Файл:" : "Сохранить макетку как (новый файл):", joinPath(dir, stem + ".board.json"));
  if (!path) return;
  if (!path.endsWith(".json")) path += ".board.json";
  const id = slug(path.split("/").pop().replace(/\.board\.json$|\.json$/, ""));
  if (st.files.some((f) => f.path === path) && !confirm(`Файл ${path} уже есть. Перезаписать?`)) return;
  const nb = { ...cur, id, format: LIB.board_format };
  if (!st.variant) { delete nb.variants; nb.title = (base.title || base.id) + " (копия)"; }
  try { await api("/api/file", { path, data: nb }); } catch (e) { return alert("Не сохранилось: " + e.message); }
  const newRef = st.schematic ? relPath(dirname(st.schPath), path) : path;
  const oldRef = st.ref, vid = st.variant;
  undoStack.push(snap()); redoStack = [];
  st.boards[newRef] = nb;
  if (detach && vid) {
    // вариант исчезает из базовой, все его экземпляры переходят на новую макетку
    const b = st.boards[oldRef]; b.variants = (b.variants || []).filter((v) => v.id !== vid); st.dirty.add(oldRef);
    for (const i of st.schematic?.instances || []) if (i.board === oldRef && i.variant === vid) { i.board = newRef; delete i.variant; st.dirty.add("#schematic"); }
  } else {
    // несохранённые правки исходной макетки отменяются: они теперь в новом файле
    if (st.dirty.has(oldRef)) {
      try { st.boards[oldRef] = (await api("/api/file?path=" + encodeURIComponent(boardFilePath(oldRef)))).data; st.dirty.delete(oldRef); }
      catch (e) { /* файла ещё нет на диске — оставляем как есть */ }
    }
    const i = st.fromInst && inst(st.fromInst);
    if (i && i.board === oldRef && confirm(`Переключить экземпляр ${i.id} на новую макетку ${path}?`)) { i.board = newRef; delete i.variant; st.dirty.add("#schematic"); }
  }
  persist(); loadFiles();
  openBoard(newRef, null, st.fromInst);
  $("#savedAs").textContent = "сохранено как " + path;
}
function addVariant() {
  const base = baseBoard();
  const title = prompt("Название варианта (например: R13 = 47к):", "вариант");
  if (!title) return;
  const id = nextId("v", (base.variants || []).map((v) => v.id));
  const d = st.variant ? variantDiff(base, st.eff) : { parts: {}, ports: {} };  // новый вариант — копия текущего
  change(() => { (base.variants ||= []).push({ id, title, parts: d.parts, ports: d.ports }); }, { ref: st.ref });
  setVariant(id);
}
function deleteVariant() {
  const base = baseBoard(), vid = st.variant;
  const users = (st.schematic?.instances || []).filter((i) => i.board === st.ref && i.variant === vid).map((i) => i.id);
  if (!confirm(`Удалить вариант «${vid}»?` + (users.length ? ` Экземпляры ${users.join(", ")} вернутся к базовой макетке.` : ""))) return;
  change(() => {
    base.variants = base.variants.filter((v) => v.id !== vid);
    for (const i of st.schematic?.instances || []) if (i.board === st.ref && i.variant === vid) { delete i.variant; st.dirty.add("#schematic"); }
  }, { ref: st.ref });
  setVariant(null);
}
function variantBar(box) {
  const base = baseBoard(), vs = base.variants || [];
  const opts = [["", "базовая"], ...vs.map((v) => [v.id, v.title || v.id])];
  box.append(el("div", { class: "variantbar" + (st.variant ? " on" : "") },
    el("div", { class: "row" }, el("b", {}, "Вариант"), selectBox(opts, st.variant || "", setVariant),
      el("button", { title: "Новый вариант: небольшие изменения этой макетки (копия текущего)", onclick: addVariant }, "+ вариант")),
    st.variant ? el("div", { class: "row" },
      inp(findVariant(base, st.variant)?.title, (v) => change(() => (findVariant(base, st.variant).title = v), { ref: st.ref }), { title: "название варианта" }),
      el("button", { title: "Сохранить вариант как отдельный файл макетки", onclick: () => saveBoardAs({ detach: true }) }, "Выделить в макетку"),
      el("button", { class: "danger", onclick: deleteVariant }, "✕")) : null,
    el("p", { class: "muted small" }, st.variant
      ? "Правки сейчас идут только в вариант: детали и выходы. В файле хранятся лишь отличия от базовой."
      : "Вариант — та же макетка с небольшими отличиями (другой номинал, лишняя деталь). Экземпляр в схеме выбирает вариант.")));
}
// таблица номиналов: rows = [[деталь, setter(value)]]
function valuesTable(parts, onSet, note) {
  const kinds = ["resistor", "capacitor", "pot", "source", "diode", "led", "transistor", "dip"];
  const list = parts.filter((p) => kinds.includes(p.kind)).sort((a, c) => kinds.indexOf(a.kind) - kinds.indexOf(c.kind) || a.id.localeCompare(c.id, "ru", { numeric: true }));
  const wrap = el("div", { class: "values" });
  if (note) wrap.append(el("p", { class: "muted small" }, note));
  if (!list.length) { wrap.append(el("p", { class: "muted" }, "нет деталей с номиналом")); return wrap; }
  const t = el("table", { class: "valtable" });
  for (const p of list) {
    const field = ["transistor", "dip", "diode", "led"].includes(p.kind) ? "model" : "value";
    const ph = { resistor: "10к", capacitor: "100н", pot: "10к", source: "9,3 В", transistor: "2N3904", dip: "LM358", diode: "1N4148", led: "красный" }[p.kind];
    const i = inp(p[field] || "", (v) => onSet(p, field, String(v).trim()), { placeholder: ph, "data-part": p.id });
    t.append(el("tr", { class: sel.ipart === p.id || sel.part === p.id ? "sel" : "" },
      el("td", {}, el("b", {}, p.id)), el("td", { class: "muted" }, p.label || LIB.kinds[p.kind]?.title || p.kind), el("td", {}, i)));
  }
  wrap.append(t);
  return wrap;
}
// номинал только у одного экземпляра: правка уходит в вариант этого экземпляра (создаётся сам)
function setInstanceValue(i, p, field, value) {
  const base = st.boards[i.board];
  change(() => {
    let v = i.variant && findVariant(base, i.variant);
    if (!v) {
      const ids = (base.variants || []).map((x) => x.id);
      const id = ids.includes(i.id) ? nextId(i.id + "_", ids) : i.id;
      v = { id, title: "для " + i.id, parts: {}, ports: {} };
      (base.variants ||= []).push(v); i.variant = id; st.dirty.add("#schematic");
    }
    const cur = clone(applyVariant(base, v.id).parts.find((x) => x.id === p.id) || p);
    if (value) cur[field] = value; else delete cur[field];
    const orig = base.parts.find((x) => x.id === p.id);
    if (orig && JSON.stringify(orig) === JSON.stringify(cur)) delete v.parts[p.id]; else v.parts[p.id] = cur;
  }, { ref: i.board });
}
function newSchematic() {
  if (st.dirty.size && !confirm("Есть несохранённые изменения. Начать новую схему?")) return;
  st.schematic = { format: LIB.schematic_format, name: "Новая схема", instances: [], links: [], ground: [] };
  st.schPath = ""; st.boards = {}; st.dirty = new Set(["#schematic"]); st.mode = "schematic"; st.ref = null;
  undoStack = []; persist(); resetView(); refresh();
}
function newBoard() {
  const name = prompt("Имя файла новой макетки (в папке проектов):", joinPath(st.curDir || (st.schPath ? dirname(st.schPath) : ""), "boards/new.board.json"));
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
// виды экземпляра на схеме: полная макетка, свёрнутая (блок), упрощённая (только управляющие выходы)
const VIEWS = [
  ["full", "полная", "макетка целиком"],
  ["block", "свёрнутая", "блок: управляющие и подключённые выходы"],
  ["simple", "упрощённая", "блок только с управляющими выходами (⚑)"],
];
const viewName = (v) => (VIEWS.find((x) => x[0] === v) || VIEWS[0])[1];
function viewSwitch(value, onchange) {
  return el("div", { class: "seg" }, VIEWS.map(([v, t, d]) =>
    el("button", { class: value !== null && v === (value || "full") ? "on" : "", title: d, onclick: () => onchange(v) }, t)));
}

function selectBox(options, value, onchange) {
  const s = el("select", {}, options.map(([v, t]) => el("option", { value: v }, t)));
  s.value = value ?? ""; s.addEventListener("change", () => onchange(s.value)); return s;
}
function textarea(value, onchange, attrs = {}) {
  const t = el("textarea", attrs); t.value = value || ""; t.onchange = () => onchange(t.value); return t;
}

// разделы правой панели (по заголовкам h3) сворачиваются; состояние запоминается
const COLLAPSED_KEY = "bb.inspector.collapsed";
let collapsed = new Set(JSON.parse(localStorage.getItem(COLLAPSED_KEY) || "[]"));
const sectionKey = (h) => st.mode + ":" + h.textContent.replace(/\(.*?\)/g, "").replace(/\s+\S*\d\S*$/, "").trim();
function makeCollapsible(box) {
  const kids = [...box.children];
  let sec = null;
  for (const k of kids) {
    if (k.tagName === "H3") {
      const key = sectionKey(k);
      const sec2 = el("section", { class: "fold isec" + (collapsed.has(key) ? " collapsed" : "") });
      const body = el("div", { class: "fold-body" });
      k.classList.add("isec-head"); k.title = "свернуть / развернуть (Alt — все разделы)";
      k.addEventListener("click", (e) => {
        const close = !sec2.classList.contains("collapsed");
        const targets = e.altKey ? [...box.querySelectorAll(".isec")] : [sec2];
        for (const s2 of targets) {
          s2.classList.toggle("collapsed", close);
          const kk = sectionKey(s2.querySelector(".isec-head"));
          close ? collapsed.add(kk) : collapsed.delete(kk);
        }
        localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...collapsed]));
      });
      box.insertBefore(sec2, k); sec2.append(k, body); sec2._body = body; sec = sec2;
    } else if (sec) sec._body.append(k);
  }
}

function renderInspector() {
  const box = $("#inspector");
  inspectorBody(box);
  makeCollapsible(box);
}
function inspectorBody(box) {
  box.innerHTML = "";
  if (isEx(openPath())) box.append(el("div", { class: "exbanner" },
    el("div", {}, el("b", {}, "Пример"), " — только для чтения. Править можно, а при сохранении он скопируется в ваши проекты."),
    el("button", { onclick: () => copyOpenExample(false) }, "Копировать в мои проекты")));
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
    el("div", { class: "grid" },
      field("название", inp(st.schematic.name, (v) => changeSch(() => (st.schematic.name = v)))),
      field("вид всех", viewSwitch(null, (v) => changeSch(() => st.schematic.instances.forEach((x) => (x.view = v)))))),
    el("h3", {}, "Как пользоваться"),
    el("ul", { class: "muted help" },
      el("li", {}, "Макетки — отдельные файлы. «+ в схему» у файла слева добавляет экземпляр; одну макетку можно добавить много раз (P1, P2 …)."),
      el("li", {}, "Связи не рисуются проводами: у выхода пишется, куда он подключён (⇄ ESP.IO34). Наведите на выход — подсветится его пара."),
      el("li", {}, "«Соединить кликами»: клик по одному выходу, потом по другому."),
      el("li", {}, "Вид экземпляра (V — переключить): полная — макетка целиком; свёрнутая — блок с управляющими и подключёнными выходами; упрощённая — блок только с управляющими (⚑). Управляющие выходы отмечаются галочкой «упр.» в свойствах выхода на макетке."),
      el("li", {}, "Двойной клик по экземпляру — редактировать его макетку."),
      el("li", {}, "Колесо — масштаб, перетаскивание фона — сдвиг, перетаскивание макетки — перестановка. R — поворот, Del — удалить, Ctrl+Z/Ctrl+S.")));
}

function inspectInstance(box, i) {
  const b = boardOf(i);
  box.append(el("h3", {}, "Экземпляр макетки"));
  box.append(el("div", { class: "grid" },
    field("id", inp(i.id, (v) => renameInstance(i, String(v).trim()))),
    field("макетка", el("span", { class: "muted" }, i.board)),
    field("вид", viewSwitch(i.view, (v) => changeSch(() => (i.view = v)))),
    field("вариант", selectBox([["", "базовая"], ...((st.boards[i.board]?.variants) || []).map((v) => [v.id, v.title || v.id])], i.variant || "",
      (v) => changeSch(() => { if (v) i.variant = v; else delete i.variant; }))),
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
  if (b) {
    box.append(el("h3", {}, `Номиналы ${i.id}`));
    const shared = (st.schematic.instances || []).filter((x) => x !== i && x.board === i.board && (x.variant || "") === (i.variant || "")).map((x) => x.id);
    box.append(valuesTable(b.parts, (p, f, v) => setInstanceValue(i, p, f, v),
      i.variant ? `Меняется вариант «${i.variant}»${shared.length ? " (он же у " + shared.join(", ") + ")" : ""}. Для всех экземпляров — в «Редактировать макетку».`
        : "Правка здесь меняет только " + i.id + " (создаётся вариант). Для всех экземпляров — в «Редактировать макетку»."));
  }
  box.append(el("div", { class: "row" },
    el("button", { onclick: () => openBoard(i.board, i.variant, i.id) }, i.variant ? "Редактировать вариант" : "Редактировать макетку"),
    el("button", { title: "Копия попадает во все множественные связи этого экземпляра; одиночные не копируются", onclick: () => duplicateInstance(i) }, "Копировать со связями"),
    el("button", { class: "danger", onclick: () => deleteInstance(i) }, "Удалить из схемы")));
  if (b && Object.values(st.schematic.instances).filter((x) => x.board === i.board).length > 1)
    box.append(el("p", { class: "muted" }, "Макетка общая для нескольких экземпляров: правка меняет их все."));
}
function linksOf() {
  const m = {};
  for (const l of st.schematic?.links || []) { const e = linkEnds(l); for (const x of e) (m[x] ||= []).push(...e.filter((y) => y !== x)); }
  return m;
}
function renameInstance(i, v) {
  if (badId(v)) return alert("id без точек, пробелов и /");
  if (inst(v)) return alert("такой id уже есть");
  const old = i.id;
  changeSch(() => {
    i.id = v;
    mapEnds((e) => (e.startsWith(old + ".") ? v + e.slice(old.length) : e));
    sel = { inst: v };
  });
}
function duplicateInstance(i) {
  // копия добавляется во все множественные связи исходного экземпляра; одиночные связи не копируются
  const id = nextId(i.id.replace(/\d+$/, "") || "P", st.schematic.instances.map((x) => x.id));
  const pos = i.position || [0, 0];
  changeSch(() => {
    st.schematic.instances.push({ ...clone(i), id, position: [pos[0], pos[1] + (i.view && i.view !== "full" ? 250 : 620)] });
    for (const l of st.schematic.links) if (isMulti(l)) {
      for (const e of l.ends.filter((e) => e.startsWith(i.id + "."))) { const ne = id + e.slice(i.id.length); if (!l.ends.includes(ne)) l.ends.push(ne); }
    }
  });
  select({ inst: id });
}
function deleteInstance(i) {
  if (!confirm(`Убрать ${i.id} из схемы вместе с его связями? Файл макетки останется.`)) return;
  changeSch(() => {
    st.schematic.instances = st.schematic.instances.filter((x) => x !== i);
    mapEnds((e) => (e.startsWith(i.id + ".") ? null : e));
    st.schematic.links = st.schematic.links.filter((l) => linkEnds(l).length >= 2 || isMulti(l));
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
    if (!linkEnds(l).includes(ep)) return;
    if (isMulti(l)) {
      ul.append(el("li", { class: "multi", onclick: () => select({ link: n }) }, el("b", {}, "⇶ " + (l.name || "связь")), ` ×${l.ends.length}`,
        el("span", { class: "x", title: "убрать этот выход из множественной связи", onclick: (e) => { e.stopPropagation(); changeSch(() => (l.ends = l.ends.filter((x) => x !== ep))); } }, "✕")));
    } else {
      const other = l.from === ep ? l.to : l.from;
      ul.append(el("li", { onclick: () => select({ port: other }) }, "⇄ " + other,
        el("span", { class: "x", onclick: (e) => { e.stopPropagation(); changeSch(() => st.schematic.links.splice(n, 1)); } }, "✕")));
    }
  });
  if (!peers.length) ul.append(el("li", { class: "muted" }, "ни к чему"));
  box.append(ul);
  const s = selectBox(endpoints().filter((e) => e !== ep && !peers.includes(e)).map((e) => [e, e]), "", () => {});
  box.append(el("div", { class: "row" }, s, el("button", { title: "одиночная связь: при копировании экземпляра не переносится", onclick: () => s.value && changeSch(() => st.schematic.links.push({ from: ep, to: s.value })) }, "+ связь")));
  const multis = st.schematic.links.map((l, n) => [l, n]).filter(([l]) => isMulti(l) && !l.ends.includes(ep));
  const ms = selectBox(multis.map(([l, n]) => [String(n), `${l.name || "связь"} (${l.ends.length})`]), "", () => {});
  box.append(el("div", { class: "row" }, ms,
    el("button", { disabled: !multis.length, onclick: () => ms.value !== "" && changeSch(() => st.schematic.links[+ms.value].ends.push(ep)) }, "+ в множественную"),
    el("button", { title: "Новая множественная связь (шина): при копировании экземпляра копия добавляется в неё сама", onclick: () => {
      const nm = prompt("Имя множественной связи (например 3V3, GND):", name); if (!nm) return;
      changeSch(() => st.schematic.links.push({ name: nm, ends: [ep] }));
      select({ link: st.schematic.links.length - 1 });
    } }, "+ новая множественная")));
  box.append(el("div", { class: "row" }, el("button", { onclick: () => select({ inst: iid }) }, "← к " + iid)));
}
function inspectLink(box, n) {
  const l = st.schematic.links[n];
  const eps = endpoints().map((e) => [e, e]);
  if (isMulti(l)) {
    box.append(el("h3", {}, "Множественная связь"), el("div", { class: "grid" },
      field("имя", inp(l.name, (v) => changeSch(() => (l.name = v || undefined))))));
    box.append(el("p", { class: "muted small" }, "Все концы соединены между собой. При копировании экземпляра копия добавляется сюда сама."));
    const ul = el("ul", { class: "list small" });
    l.ends.forEach((e, k) => ul.append(el("li", { onclick: () => select({ port: e }), onmouseenter: () => highlight({ ports: [e] }), onmouseleave: () => highlight() }, e,
      el("span", { class: "x", onclick: (ev) => { ev.stopPropagation(); changeSch(() => l.ends.splice(k, 1)); } }, "✕"))));
    box.append(ul);
    const s = selectBox(eps.filter(([e]) => !l.ends.includes(e)), "", () => {});
    box.append(el("div", { class: "row" }, s, el("button", { onclick: () => s.value && changeSch(() => l.ends.push(s.value)) }, "+ выход")));
  } else {
    box.append(el("h3", {}, "Одиночная связь"), el("div", { class: "grid" },
      field("от", selectBox(eps, l.from, (v) => changeSch(() => (l.from = v)))),
      field("к", selectBox(eps, l.to, (v) => changeSch(() => (l.to = v)))),
      field("подпись", inp(l.label, (v) => changeSch(() => (l.label = v || undefined))))));
    box.append(el("p", { class: "muted small" }, "Одиночная связь при копировании экземпляра не переносится. Сделайте её множественной, если копии должны подключаться сюда же (питание, земля, общая шина)."));
    box.append(el("div", { class: "row" }, el("button", { onclick: () => {
      const nm = prompt("Имя множественной связи:", l.from.split(".")[1] || "шина"); if (!nm) return;
      changeSch(() => (st.schematic.links[n] = { name: nm, ends: [l.from, l.to] }));
    } }, "Сделать множественной")));
  }
  box.append(el("div", { class: "row" }, el("button", { class: "danger", onclick: () => { changeSch(() => st.schematic.links.splice(n, 1)); sel = {}; refresh(); } }, "Удалить связь")));
}
function inspectBoard(box, b) {
  variantBar(box);
  addPartSection(box, b);
  box.append(el("h3", {}, "Номиналы"));
  box.append(valuesTable(b.parts, (p, f, v) => changeBoard(() => { if (v) p[f] = v; else delete p[f]; }),
    st.variant ? "Меняется только этот вариант." : (st.schematic ? "Меняется у всех экземпляров этой макетки, кроме тех, где деталь переопределена вариантом." : null)));
  box.append(el("h3", {}, "Макетка"));
  box.append(el("div", { class: st.variant ? "grid disabled" : "grid" },
    field("id", inp(b.id, (v) => { if (badId(v)) return alert("id без точек и пробелов"); changeBoard(() => (b.id = v)); })),
    field("название", inp(b.title, (v) => changeBoard(() => (b.title = v)))),
    field("рядов", inp(b.rows, (v) => changeBoard(() => (b.rows = Math.max(2, Math.min(200, v | 0)))), { type: "number", min: 2, max: 200 })),
    field("шины ±", inp(b.rails !== false, (v) => changeBoard(() => (b.rails = v)), { type: "checkbox" })),
    field("шины разрезаны", inp(!!b.split_rails, (v) => changeBoard(() => (b.split_rails = v)), { type: "checkbox" }))));
  box.append(el("div", { class: "grid" }, field("ориентация", el("div", { class: "row" },
      el("button", { title: "повернуть против часовой", onclick: () => rotateBoard(270) }, "⟲ 90°"),
      el("button", { title: "повернуть по часовой", onclick: () => rotateBoard(90) }, "⟳ 90°"),
      el("span", { class: "muted" }, `${boardRot()}°`)))));
  {
    const i = fromInstance(), o = baseBoard()?.orientation || 0;
    box.append(el("p", { class: "muted small" }, "Ориентация сохраняется в макетке: так она стоит в редакторе и у новых экземпляров на схеме." +
      (i ? ` Открыта из ${i.id} — поворот меняет и его.` + (o !== (i.rotation || 0) ? ` Сейчас у макетки ${o}°, у ${i.id} ${i.rotation || 0}°.` : "") : "")));
  }
  box.append(el("label", { class: "muted" }, "подзаголовок листа"), textarea(b.description, (v) => changeBoard(() => (b.description = v)), { style: "min-height:34px" }));
  blockSection(box, b);


  box.append(el("h3", {}, "Выходы (точка или плашка с именем и цветом)"));
  for (const port of b.ports) box.append(portCard(b, port));
  const pn = inp(pv.portName, (v) => (pv.portName = v), { placeholder: "имя, напр. OUT1" });
  box.append(el("div", { class: "row" }, pn, el("button", { onclick: () => { pv.portName = pn.value; startPort(b); } }, "+ выход")));

  box.append(el("h3", {}, `Детали (${b.parts.length})`));
  const ul = el("ul", { class: "list small" });
  const order = Object.keys(LIB.kinds);
  for (const p of [...b.parts].sort((a, c) => order.indexOf(a.kind) - order.indexOf(c.kind) || a.id.localeCompare(c.id, "ru", { numeric: true }))) {
    ul.append(el("li", { onclick: () => select({ part: p.id }) }, el("b", {}, p.id),
      el("span", { class: "muted" }, `${partPinsText(p).replace(/-/g, "−")} ${p.value || p.model || p.text || ""}${p.label ? " · " + p.label : ""}`),
      el("span", { class: "x", onclick: (e) => { e.stopPropagation(); changeBoard(() => (b.parts = b.parts.filter((x) => x !== p))); } }, "✕")));
  }
  box.append(ul);
  box.append(el("h3", {}, "Примечания (на листе сборки)"),
    textarea((b.notes || []).join("\n"), (v) => changeBoard(() => (b.notes = v.split("\n").filter((s) => s.trim())))));
  box.append(el("div", { class: "row" },
    el("button", { onclick: downloadSheet }, "⇩ SVG листа сборки"),
    el("button", { onclick: () => download(`${slug(b.id)}.board.json`, JSON.stringify(b, null, 1)) }, "⇩ JSON")));
}
// ---- вид макетки-блоком на схеме (свёрнутая / упрощённая): board.block
const SIDES = [["auto", "авто"], ["left", "← слева"], ["right", "справа →"], ["top", "↑ сверху"], ["bottom", "↓ снизу"]];
function blockSideOf(b, port) {
  const s = (b.block?.sides || {})[port.name];
  if (["left", "right", "top", "bottom"].includes(s)) return s;
  return ["in", "power", "gnd"].includes(port.dir || "") ? "left" : "right";
}
function blockOrdered(b) {
  const order = b.block?.order || [], rank = (n) => (order.includes(n) ? order.indexOf(n) : order.length);
  return b.ports.map((p, k) => [p, k]).sort((x, y) => rank(x[0].name) - rank(y[0].name) || x[1] - y[1]).map((x) => x[0]);
}
function cleanBlock(b) {
  const k = b.block; if (!k) return;
  for (const f of ["shape", "width", "fill", "label"]) if (k[f] === "" || k[f] == null) delete k[f];
  if (k.sides) { for (const n of Object.keys(k.sides)) if (k.sides[n] === "auto") delete k.sides[n]; if (!Object.keys(k.sides).length) delete k.sides; }
  if (k.order && !k.order.length) delete k.order;
  if (!Object.keys(k).length) delete b.block;
}
const setBlock = (b, fn) => changeBoard(() => { b.block = b.block || {}; fn(b.block); cleanBlock(b); });
function moveBlockPort(b, port, dir) {
  const list = blockOrdered(b), side = blockSideOf(b, port);
  const same = list.filter((p) => blockSideOf(b, p) === side), k = same.indexOf(port), other = same[k + dir];
  if (!other) return;
  const names = list.map((p) => p.name), a = names.indexOf(port.name), z = names.indexOf(other.name);
  [names[a], names[z]] = [names[z], names[a]];
  setBlock(b, (blk) => (blk.order = names));
}
function blockSection(box, b) {
  const blk = b.block || {}, off = !!st.variant;
  box.append(el("h3", {}, "Блок на схеме"));
  box.append(el("p", { class: "muted small" }, "Так макетка выглядит на схеме в видах «свёрнутая» и «упрощённая». Свёрнутая показывает управляющие и подключённые выходы, упрощённая — только управляющие (⚑)." + (off ? " Настраивается у базовой макетки." : "")));
  const shapes = Object.entries(LIB.block_shapes || { rect: "прямоугольник" });
  box.append(el("div", { class: off ? "grid disabled" : "grid" },
    field("форма", selectBox(shapes, blk.shape || "rect", (v) => setBlock(b, (k) => (k.shape = v === "rect" ? "" : v)))),
    field("ширина", inp(blk.width || 9, (v) => setBlock(b, (k) => (k.width = +v === 9 ? "" : Math.max(4, Math.min(60, +v || 9)))), { type: "number", min: 4, max: 60, title: "в шагах отверстий; растёт сама, если подписи не влезают" })),
    field("фон", inp(blk.fill || "#ffffff", (v) => setBlock(b, (k) => (k.fill = v === "#ffffff" ? "" : v)), { type: "color", style: "width:2.4em;flex:none" })),
    field("подпись", inp(blk.label || "", (v) => setBlock(b, (k) => (k.label = v)), { placeholder: b.title || b.id, title: "вторая строка блока (по умолчанию — название макетки)" }))));
  const t = el("table", { class: "valtable blocktable" + (off ? " disabled" : "") });
  for (const p of blockOrdered(b)) {
    const side = (blk.sides || {})[p.name] || "auto";
    t.append(el("tr", {},
      el("td", {}, el("span", { class: "swatch", style: `background:${portColor(p)}` }), el("b", {}, p.name)),
      el("td", {}, el("label", { title: "управляющий: виден и в упрощённом виде" },
        inp(!!p.control, (v) => changeBoard(() => { if (v) p.control = true; else delete p.control; }), { type: "checkbox" }), "⚑")),
      el("td", {}, selectBox(SIDES, side, (v) => setBlock(b, (k) => { k.sides = k.sides || {}; k.sides[p.name] = v; }))),
      el("td", { class: "nowrap" },
        el("button", { class: "mini", title: "выше / левее", onclick: () => moveBlockPort(b, p, -1) }, "↑"),
        el("button", { class: "mini", title: "ниже / правее", onclick: () => moveBlockPort(b, p, 1) }, "↓"))));
  }
  box.append(t);
  const prev = el("div", { class: "blockprev" }, el("span", { class: "muted small" }, "превью…"));
  box.append(prev);
  const data = clone(b); delete data.variant;
  Promise.all(["all", "simple"].map((view) => api("/api/render", { mode: "block", board: data, view }).catch(() => null)))
    .then(([a, z]) => {
      prev.innerHTML = "";
      const fig = (r, cap) => { const d = el("div"); d.innerHTML = r.svg; return el("figure", {}, d, el("figcaption", {}, cap)); };
      if (a) prev.append(fig(a, "все выходы"));
      if (z) prev.append(fig(z, "упрощённая"));
    });
}

// «Добавить деталь»: палитра, а при выбранной детали — карточка её будущего номинала
let newPartFocus = "";
function addPartSection(box, b) {
  box.append(el("h3", {}, "Добавить деталь"));
  const pal = el("div", { class: "palette" });
  for (const [k, d] of Object.entries(LIB.kinds)) pal.append(el("button", { onclick: () => startPlace(b, k) }, d.title));
  box.append(pal);
  const placing = tool.type === "place" && !tool.existing;
  if (!placing) { box.append(el("p", { class: "muted small" }, "Выберите деталь — откроется её номинал; задайте его, затем кликайте по отверстиям.")); return; }
  const k = tool.kind, f = NEW_PART_FIELDS[k], nv = newPartVal(k);
  const card = el("div", { class: "newpart" },
    el("div", { class: "newpart-title" }, el("b", {}, `${LIB.kinds[k]?.title || k} ${tool.id}`),
      el("span", { class: "muted" }, ` · ножка ${tool.pinNames[tool.picked.length] || tool.picked.length + 1} из ${tool.need}`)));
  let focusEl = null;
  const keys = (i) => i.addEventListener("keydown", (e) => {
    if (e.key === "Enter") i.blur();
    if (e.key === "Escape") { i.blur(); setTool({ type: "select" }); }
  });
  if (f) {
    const [key, label, ph, quick] = f;
    const i = inp(nv[key] || "", (v) => { nv[key] = String(v).trim(); setTool(tool); }, { placeholder: ph, title: "Получит следующая поставленная деталь этого вида" });
    i.addEventListener("input", () => (nv[key] = i.value.trim()));
    keys(i); focusEl = i;
    card.append(el("div", { class: "grid" }, field(label, i)));
    card.append(el("div", { class: "chips" }, quick.map((q) => el("button", { class: "mini" + (nv[key] === q ? " on" : ""),
      onclick: () => { nv[key] = q; setTool(tool); renderInspector(); } }, q))));
  }
  if (k === "dip") card.append(el("div", { class: "grid" }, field("ножек", inp(pv.dipSize, (v) => (pv.dipSize = v), { type: "number", min: 4, max: 40, step: 2 }))));
  if (k === "esp32") card.append(el("div", { class: "grid" }, field("плата", selectBox(Object.entries(LIB.presets).map(([x, v]) => [x, v.title]), pv.preset, (v) => (pv.preset = v)))));
  if (k === "tag") {
    const i = inp(pv.text, (v) => (pv.text = v), { placeholder: "+9,3 В" });
    i.addEventListener("input", () => (pv.text = i.value)); keys(i); focusEl = i;
    card.append(el("div", { class: "grid" }, field("текст", i)));
  }
  if (k === "wire") card.append(el("p", { class: "muted small" }, "У провода номинала нет."));
  card.append(el("p", { class: "muted small" }, "Enter — готово, теперь кликайте по отверстиям. Номинал сохраняется для следующих таких же деталей. Esc — закончить."));
  box.append(card);
  // фокус в поле номинала, когда только что выбрали деталь (а не после каждой ножки)
  const fk = `${k}:${tool.id}`;
  if (focusEl && newPartFocus !== fk && tool.picked.length === 0) { newPartFocus = fk; setTimeout(() => { focusEl.focus(); focusEl.select(); }, 0); }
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
    const ids = st.schematic.instances.filter((i) => i.board === st.ref && (!st.variant || i.variant === st.variant)).map((i) => i.id);
    changeSch(() => mapEnds((e) => (ids.some((id) => e === `${id}.${old}`) ? e.slice(0, e.indexOf(".") + 1) + v : e)));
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
    rows.push(field("правый столбец", inp(p.right_col || "", (v) => changeBoard(() => { if (/^[a-j]$/.test(v)) p.right_col = v; else delete p.right_col; }), { placeholder: LIB.presets[p.preset]?.span ? `авто (через ${LIB.presets[p.preset].span} столбцов)` : "авто (зеркально)" })));
  }
  if (p.kind === "tag") rows.push(field("текст", inp(p.text, (v) => changeBoard(() => (p.text = v)))));
  else if (p.kind !== "esp32") rows.push(field("номинал", inp(p.value, (v) => changeBoard(() => { if (v) p.value = v; else delete p.value; }))));
  if (["dip", "transistor", "diode", "led"].includes(p.kind)) rows.push(field("модель", inp(p.model, (v) => changeBoard(() => { if (v) p.model = v; else delete p.model; }))));
  rows.push(field("доп. название", inp(p.label, (v) => changeBoard(() => { if (v) p.label = v; else delete p.label; }), { placeholder: "напр. опора, делитель", title: "Пишется рядом с деталью на макетке и в списках" })));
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
      const nv = newPartVal(t.kind), f = NEW_PART_FIELDS[t.kind];
      if (t.kind === "dip") p.size = +pv.dipSize || 8;
      else if (t.kind === "esp32") p.preset = pv.preset;
      else if (t.kind === "tag") p.text = pv.text || "метка";
      if (f && nv[f[0]]) p[f[0]] = nv[f[0]];
      b.parts.push(p);
    }
    if (t.kind === "dip" || t.kind === "esp32") p.pin1 = t.picked[0];
    else if (t.kind === "tag") p.at = t.picked[0];
    else if (t.kind === "transistor") p.pins = Object.fromEntries(t.pinNames.map((n, i) => [n, t.picked[i]]));
    else p.pins = t.picked.slice();
  });
  // гибкие детали можно ставить подряд; микросхему, ESP32 и метку — по одной (иначе лишний клик плодит копии)
  if (!t.existing && !["dip", "esp32", "tag"].includes(t.kind)) startPlace(b, t.kind);
  else if (!t.existing) { setTool({ type: "select" }); select({ part: t.id }); }
  else { setTool({ type: "select" }); select({ part: t.existing }); }
}
function onPort(ep) {
  if (st.mode === "board") return select({ bport: ep.slice(ep.indexOf(".") + 1) });
  if (tool.type !== "connect") return select({ port: ep });
  if (!tool.first) return setTool({ type: "connect", first: ep });
  if (tool.first === ep) return;
  const a = tool.first;
  if (st.schematic.links.some((l) => linkEnds(l).includes(a) && linkEnds(l).includes(ep))) return setTool({ type: "connect" });
  changeSch(() => st.schematic.links.push({ from: a, to: ep }));
  setTool({ type: "connect" });
}

// ------------------------------------------------------------------ мышь
function svgPoint(evt) {
  const svg = $("#canvas svg"); const pt = svg.createSVGPoint(); pt.x = evt.clientX; pt.y = evt.clientY;
  return pt.matrixTransform(svg.getScreenCTM().inverse());
}
let drag = null, suppressClick = false;

// ---- перетаскивание деталей и выходов на макетке
// гибкие детали (провод, резистор, конденсатор, диод, светодиод, потенциометр, источник): за конец —
// двигается одна ножка, за середину — деталь целиком; фиксированные (DIP, ESP32, транзистор, метка) —
// только целиком. Всё прилипает к отверстиям.
const FLEX_KINDS = ["wire", "resistor", "capacitor", "diode", "led", "pot", "source"];
function holeCenters() {
  const out = {};
  for (const c of $("#canvas").querySelectorAll(".hole")) { const r = c.getBoundingClientRect(); out[c.dataset.h] = { x: r.x + r.width / 2, y: r.y + r.height / 2 }; }
  return out;
}
function nearestHole(hc, x, y, maxD) {
  let best = null, bd = Infinity;
  for (const [h, c] of Object.entries(hc)) { const d = Math.hypot(c.x - x, c.y - y); if (d < bd) { bd = d; best = h; } }
  return bd <= maxD ? best : null;
}
function pitchPx(hc) {
  const a = hc.a1 || Object.values(hc)[0], b = hc.a2 || Object.values(hc)[1];
  return a && b ? Math.hypot(a.x - b.x, a.y - b.y) : 18;
}
// «якоря» детали: отверстия, которые надо сдвинуть при переносе целиком
function partAnchors(p) {
  const out = [];
  if (Array.isArray(p.pins)) p.pins.forEach((h, i) => out.push({ get: () => h, set: (q, v) => (q.pins[i] = v), h }));
  else if (p.pins && typeof p.pins === "object") Object.entries(p.pins).forEach(([k, h]) => out.push({ h, set: (q, v) => (q.pins[k] = v) }));
  if (p.pin1) {
    out.push({ h: p.pin1, set: (q, v) => (q.pin1 = v) });
    if (p.right_col) { const row = String(p.pin1).replace(/^[a-j]/i, ""); out.push({ h: p.right_col + row, set: (q, v) => (q.right_col = String(v).replace(/\d+$/, "")) }); }
  }
  if (p.at) out.push({ h: p.at, set: (q, v) => (q.at = v) });
  return out;
}
function dragOverlay(svgEl, items) {
  svgEl.querySelector("#dragov")?.remove();
  if (!items) return;
  const g = document.createElementNS("http://www.w3.org/2000/svg", "g"); g.id = "dragov"; g.setAttribute("pointer-events", "none");
  g.innerHTML = items; svgEl.append(g);
}
function startBoardDrag(e, t) {
  const b = curBoard(); if (!b) return false;
  const hc = holeCenters(), pitch = pitchPx(hc);
  const grab = nearestHole(hc, e.clientX, e.clientY, pitch * 0.75);
  const portEl = t.closest(".port[data-port]");
  if (portEl) {
    const name = portEl.dataset.port.slice(portEl.dataset.port.indexOf(".") + 1), port = b.ports.find((x) => x.name === name);
    if (!port || !hc[port.hole]) return false;
    drag = { kind: "bport", name, hc, pitch, from: port.hole, g: portEl, start: { x: e.clientX, y: e.clientY }, moved: false };
    return true;
  }
  const partEl = t.closest(".part"); if (!partEl) return false;
  const p = b.parts.find((x) => x.id === partEl.dataset.p); if (!p) return false;
  const anchors = partAnchors(p).filter((a) => hc[a.h]);
  if (!anchors.length) return false;
  let leg = -1;
  if (FLEX_KINDS.includes(p.kind) && Array.isArray(p.pins)) {
    p.pins.forEach((h, i) => { const c = hc[h]; if (c && Math.hypot(c.x - e.clientX, c.y - e.clientY) < pitch * 0.45) leg = i; });
  }
  drag = { kind: "bpart", id: p.id, leg, hc, pitch, anchors, grab, g: partEl, start: { x: e.clientX, y: e.clientY }, moved: false, target: null };
  return true;
}
function moveBoardDrag(e) {
  const d = drag, svgEl = $("#canvas svg");
  if (Math.abs(e.clientX - d.start.x) + Math.abs(e.clientY - d.start.y) > 3) d.moved = true;
  if (!d.moved) return;
  const toSvg = (c) => svgPoint({ clientX: c.x, clientY: c.y });
  if (d.kind === "bport" || d.leg >= 0) {
    const h = nearestHole(d.hc, e.clientX, e.clientY, d.pitch * 0.75);
    d.target = h;
    if (!h) return dragOverlay(svgEl, "");
    const c = toSvg(d.hc[h]);
    let lines = "";
    if (d.kind === "bpart") {
      const p = curBoard().parts.find((x) => x.id === d.id);
      p.pins.forEach((o, i) => { if (i !== d.leg && d.hc[o]) { const a = toSvg(d.hc[o]); lines += `<line x1="${a.x}" y1="${a.y}" x2="${c.x}" y2="${c.y}" stroke="#e63946" stroke-width="3" stroke-dasharray="5 3"/>`; } });
    }
    return dragOverlay(svgEl, lines + `<circle cx="${c.x}" cy="${c.y}" r="6" fill="none" stroke="#e63946" stroke-width="2.5"/>`);
  }
  // деталь целиком: мышь сдвинулась на (dx, dy) — каждый якорь прилипает к ближайшему отверстию
  const dx = e.clientX - d.start.x, dy = e.clientY - d.start.y;
  const moved = d.anchors.map((a) => nearestHole(d.hc, d.hc[a.h].x + dx, d.hc[a.h].y + dy, d.pitch * 0.75));
  // все якоря должны сдвинуться одинаково (иначе деталь «порвётся» о центральную канавку)
  const ok = moved.every(Boolean) && moved.every((h, i) => {
    const ex = d.hc[h].x - d.hc[d.anchors[i].h].x, ey = d.hc[h].y - d.hc[d.anchors[i].h].y;
    const e0x = d.hc[moved[0]].x - d.hc[d.anchors[0].h].x, e0y = d.hc[moved[0]].y - d.hc[d.anchors[0].h].y;
    return Math.abs(ex - e0x) < d.pitch * 0.3 && Math.abs(ey - e0y) < d.pitch * 0.3;
  });
  d.target = ok ? moved : null;
  const a0 = toSvg(d.hc[d.anchors[0].h]), a1 = moved[0] ? toSvg(d.hc[moved[0]]) : toSvg({ x: d.hc[d.anchors[0].h].x + dx, y: d.hc[d.anchors[0].h].y + dy });
  d.g.setAttribute("transform", `translate(${a1.x - a0.x} ${a1.y - a0.y})`);
  d.g.style.opacity = d.target ? "" : "0.35";
}
function endBoardDrag(d) {
  dragOverlay($("#canvas svg"), null);
  d.g.removeAttribute("transform"); d.g.style.opacity = "";
  if (!d.moved || !d.target) return;
  const b = curBoard();
  if (d.kind === "bport") {
    if (d.target === d.from) return;
    changeBoard(() => { const port = b.ports.find((x) => x.name === d.name); if (port) port.hole = d.target; });
    return select({ bport: d.name });
  }
  if (d.leg >= 0) {
    const p = b.parts.find((x) => x.id === d.id);
    if (!p || p.pins[d.leg] === d.target || p.pins.some((h, i) => i !== d.leg && h === d.target)) return;
    changeBoard(() => (p.pins[d.leg] = d.target));
  } else {
    if (d.target.every((h, i) => h === d.anchors[i].h)) return;
    changeBoard(() => { const p = b.parts.find((x) => x.id === d.id); if (p) d.anchors.forEach((a, i) => a.set(p, d.target[i])); });
  }
  select({ part: d.id });
}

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
    if (e.button === 0 && st.mode === "board" && tool.type === "select" && t.closest(".part,.port[data-port]") && startBoardDrag(e, t)) { e.preventDefault(); return; }
    if (e.button === 0 && st.mode === "schematic" && t.classList.contains("inst-bg") && tool.type === "select") {
      drag = { kind: "inst", id: t.dataset.i, g: t.closest(".inst"), start: svgPoint(e), dx: 0, dy: 0, moved: false }; return;
    }
    if (e.button === 1 || (e.button === 0 && !t.closest(".hole,.part,.port"))) {
      drag = { kind: "pan", x: e.clientX, y: e.clientY, tx: view.tx, ty: view.ty, moved: false, onBg: t.classList.contains("inst-bg") ? t.dataset.i : null };
    }
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    if (drag.kind === "bpart" || drag.kind === "bport") return moveBoardDrag(e);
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
    if (d.kind === "bpart" || d.kind === "bport") { suppressClick = d.moved; setTimeout(() => (suppressClick = false), 80); return endBoardDrag(d); }
    if (d.kind === "inst") {
      const i = inst(d.id);
      if (d.moved && i) { const sn = (v) => Math.round(v / 9) * 9; changeSch(() => (i.position = [sn(i.position[0] + d.dx), sn(i.position[1] + d.dy)])); }
      select({ inst: d.id });
    } else if (!d.moved && tool.type === "select") { select({}); highlight(); }
  });
  wrap.addEventListener("click", (e) => {
    if (suppressClick) { suppressClick = false; return; }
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
    if (part && st.mode === "schematic") { select({ inst: part.dataset.i, ipart: part.dataset.p }); $(`#inspector input[data-part="${CSS.escape(part.dataset.p)}"]`)?.focus(); return; }
  });
  wrap.addEventListener("dblclick", (e) => {
    const g = e.target.closest(".inst");
    if (st.mode === "schematic" && g) { const i = inst(g.dataset.i); if (i) openBoard(i.board, i.variant, i.id); }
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
  if (st.mode === "board") return downloadBoardSvg();
  const r = await api("/api/render", { mode: "schematic", schematic: st.schematic, boards: st.boards });
  download(`${slug(st.schematic.name)}.svg`, r.svg, "image/svg+xml");
}
// ------------------------------------------------------------------ слои сборки
// слой = одинаковые детали (провода, резисторы…), в порядке сборки; метки видны всегда
function boardLayers(b = curBoard()) {
  const parts = b?.parts || [];
  return (LIB.assembly_layers || []).map((l) => ({ ...l, parts: parts.filter((p) => l.kinds.includes(p.kind)).map((p) => p.id) })).filter((l) => l.parts.length);
}
function setLayer(n) {
  const lays = boardLayers();
  st.layer = n === null || !lays.length ? null : Math.max(0, Math.min(lays.length - 1, n));
  renderLayerBar(); applyLayer();
}
function applyLayer() {
  const c = $("#canvas"), lays = st.mode === "board" ? boardLayers() : [];
  const idx = {}; lays.forEach((l, n) => l.parts.forEach((id) => (idx[id] = n)));
  const cur = st.layer;
  c.querySelectorAll(".part").forEach((g) => {
    const n = idx[g.dataset.p], on = cur !== null && cur !== undefined && n !== undefined;
    g.classList.toggle("lay-dim", on && n < cur);
    g.classList.toggle("lay-hide", on && n > cur);
  });
}
function renderLayerBar() {
  let bar = $("#layerBar");
  if (!bar) { bar = el("div", { id: "layerBar", class: "floating" }); $("#canvasWrap").append(bar); }
  const lays = st.mode === "board" ? boardLayers() : [];
  if (st.layer != null && st.layer >= lays.length) st.layer = lays.length ? lays.length - 1 : null;
  bar.hidden = lays.length < 1; bar.innerHTML = "";
  if (bar.hidden) return;
  const cur = st.layer;
  bar.append(el("span", { class: "muted lb-title", title: "Сборка по слоям: выбранный слой ярко, уже поставленные — бледно, следующих ещё нет" }, "Слои"),
    el("button", { class: "icon ghost", title: "предыдущий слой ( , )", disabled: cur === null || cur === 0 ? "" : undefined, onclick: () => setLayer(cur === null ? 0 : cur - 1) }, "◀"),
    el("button", { class: "ghost" + (cur === null ? " on" : ""), title: "все детали", onclick: () => setLayer(null) }, "Все"),
    ...lays.map((l, n) => el("button", { class: "ghost" + (cur === n ? " on" : "") + (cur !== null && n < cur ? " done" : ""), title: `${l.title}: ${l.parts.join(", ")}`, onclick: () => setLayer(n) },
      `${n + 1}. ${l.title}`, el("span", { class: "count" }, String(l.parts.length)))),
    el("button", { class: "icon ghost", title: "следующий слой ( . )", disabled: cur === lays.length - 1 ? "" : undefined, onclick: () => setLayer(cur === null ? 0 : cur + 1) }, "▶"));
}
// SVG макетки: спрашиваем, целиком или по слоям
function askSvgMode() {
  return new Promise((resolve) => {
    const lays = boardLayers(), n = lays.length;
    const close = (v) => { box.remove(); document.removeEventListener("keydown", esc, true); resolve(v); };
    const esc = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(null); } };
    const opt = (v, title, sub) => el("button", { class: "svgopt", onclick: () => close(v) }, el("b", {}, title), el("span", { class: "muted small" }, sub));
    const box = el("div", { class: "modal", onclick: (e) => { if (e.target === box) close(null); } },
      el("div", { class: "modal-card svgask", role: "dialog" },
        el("div", { class: "modal-head" }, el("b", {}, "Сохранить SVG макетки по слоям?")),
        el("div", { class: "svgopts" },
          opt("layers", "По слоям — один лист", n ? `${n} слоёв сборки (${lays.map((l) => l.title.toLowerCase()).join(", ")}) + «всё вместе», со спецификацией` : "слоёв нет"),
          opt("files", "По слоям — файл на каждый слой", `${n + 1} файлов: слой ярко, уже собранные бледно`),
          st.layer != null ? opt("current", `Только текущий слой: ${st.layer + 1}. ${lays[st.layer]?.title}`, "как сейчас на экране") : null,
          opt("single", "Целиком", "вся макетка одной картинкой, со спецификацией")),
        el("div", { class: "row", style: "justify-content:flex-end" }, el("button", { onclick: () => close(null) }, "Отмена"))));
    document.body.append(box); document.addEventListener("keydown", esc, true);
    box.querySelector(".svgopt")?.focus();
  });
}
async function downloadBoardSvg() {
  const b = curBoard(); if (!b) return;
  const how = boardLayers().length ? await askSvgMode() : "single";
  if (!how) return;
  const rotation = boardRot(), name = slug(b.id || "board");
  const get = (panels) => api("/api/render", { mode: "sheet", board: b, panels, rotation }).then((r) => r.svg);
  try {
    if (how === "single") download(`${name}.svg`, await get("single"), "image/svg+xml");
    else if (how === "layers") download(`${name}_слои.svg`, await get("layers"), "image/svg+xml");
    else if (how === "current") download(`${name}_слой${st.layer + 1}.svg`, await get(`layer:${st.layer + 1}`), "image/svg+xml");
    else {
      const lays = boardLayers();
      for (let n = 1; n <= lays.length + 1; n++) {
        const t = n <= lays.length ? slug(lays[n - 1].key) : "all";
        download(`${name}_${n}_${t}.svg`, await get(`layer:${n}`), "image/svg+xml");
        await new Promise((r) => setTimeout(r, 250));  // браузеры не любят пачку скачиваний разом
      }
    }
  } catch (e) { alert("Не сохранилось: " + e.message); }
}

// ------------------------------------------------------------------ запуск
async function init() {
  LIB = await api("/api/library");
  try {
    const s = JSON.parse(localStorage.getItem("bb2.state") || "null");
    if (s) Object.assign(st, { schematic: s.schematic, schPath: s.schPath || "", boards: s.boards || {}, dirty: new Set(s.dirty || []), mode: s.mode || "schematic", ref: s.ref, fromInst: s.fromInst || null });
    if (s && s.variant && st.boards[st.ref] && findVariant(st.boards[st.ref], s.variant)) { st.variant = s.variant; st.eff = applyVariant(st.boards[st.ref], s.variant); }
    fixSel();
  } catch { /* пусто */ }
  $("#btnNewSch").onclick = newSchematic;
  $("#btnNewBoard").onclick = newBoard;
  $("#btnSave").onclick = saveAll;
  if ($("#btnSaveAs")) $("#btnSaveAs").onclick = () => saveBoardAs();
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
    const ae = document.activeElement;
    let typing = ["INPUT", "TEXTAREA", "SELECT"].includes(ae?.tagName);
    // буквы — по физической клавише (e.code), чтобы Ctrl+Z, R, V работали и в русской раскладке
    const k = /^Key[A-Z]$/.test(e.code || "") ? e.code.slice(3).toLowerCase() : e.key.toLowerCase();
    if ((e.ctrlKey || e.metaKey) && k === "s") { e.preventDefault(); saveAll(); return; }
    // Ctrl+Z в поле, которое ещё не правили, — отмена в редакторе, а не в поле
    if (typing && (e.ctrlKey || e.metaKey) && (k === "z" || k === "y") && (ae.tagName === "SELECT" || ae.type === "checkbox" || ae.type === "color" || ae.value === ae.defaultValue)) { ae.blur(); typing = false; }
    if (typing) return;
    if ((e.ctrlKey || e.metaKey) && k === "z") { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
    if ((e.ctrlKey || e.metaKey) && k === "y") { e.preventDefault(); redo(); return; }
    if (e.key === "Escape") { setTool({ type: "select" }); highlight(); return; }
    if (st.mode === "schematic" && sel.inst && k === "v") {
      const i = inst(sel.inst), n = VIEWS.findIndex((x) => x[0] === (i.view || "full"));
      changeSch(() => (i.view = VIEWS[(n + (e.shiftKey ? VIEWS.length - 1 : 1)) % VIEWS.length][0]));
    }
    if (st.mode === "board" && !e.ctrlKey && !e.metaKey && (e.code === "Comma" || e.code === "Period")) {
      // , и . (Б и Ю) — слои сборки назад/вперёд; за первым и последним — «все»
      const n = boardLayers().length, cur = st.layer;
      if (n) { e.preventDefault(); setLayer(e.code === "Period" ? (cur === null ? 0 : cur + 1 >= n ? null : cur + 1) : (cur === null ? n - 1 : cur === 0 ? null : cur - 1)); }
      return;
    }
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

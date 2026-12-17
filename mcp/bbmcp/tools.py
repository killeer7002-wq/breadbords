"""Инструменты MCP для макеток p-bit: файлы макеток (*.board.json) и схем (*.schematic.json).

Вся логика формата (нормализация, проверка, цепи, SVG) берётся из tools/breadboard/bbkit,
так что сервер видит файлы ровно так же, как редактор на localhost. Формат: tools/breadboard/FORMAT.md.
"""
from __future__ import annotations

import base64
import copy
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .protocol import Server, ToolError

HERE = Path(__file__).resolve().parent.parent          # tools/breadboard/mcp
DEFAULT_BB_HOME = HERE.parent                           # tools/breadboard

M = None  # bbkit.model
R = None  # bbkit.render

EX = "@examples/"   # примеры из репозитория (tools/breadboard/examples), только для чтения
BOARD_SUFFIX = ".board.json"
SCHEM_SUFFIX = ".schematic.json"


def load_bbkit(bb_home: Path) -> Path:
    """Импортирует bbkit из tools/breadboard (или из BB_HOME)."""
    global M, R
    bb_home = bb_home.resolve()
    if not (bb_home / "bbkit").is_dir():
        raise SystemExit(f"не нашёл bbkit в {bb_home} — укажите --bb-home или BB_HOME")
    if str(bb_home) not in sys.path:
        sys.path.insert(0, str(bb_home))
    M = importlib.import_module("bbkit.model")
    R = importlib.import_module("bbkit.render")
    for name in ("normalize_board", "normalize_schematic", "validate_board", "validate_schematic",
                 "netlist", "to_spice", "part_legs", "strip_of", "resolve_boards", "file_kind"):
        if not hasattr(M, name):
            raise SystemExit(f"bbkit.model без {name}() — сервер рассчитан на формат pbit-board/2")
    return bb_home


# ====================================================================== файлы

class Store:
    """Файлы внутри папки проектов. Пишет атомарно и помнит прошлые версии для undo."""

    def __init__(self, root: Path, examples: Path | None = None):
        self.root = root.expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.examples = examples.resolve() if examples and examples.is_dir() else None
        self.history: dict[Path, list[str | None]] = {}

    def _inside(self, p: Path, rel: str, root: Path | None = None) -> Path:
        root = root or self.root
        p = p.resolve()
        if p != root and root not in p.parents:
            raise ToolError(f"путь вне папки {'примеров' if root != self.root else 'проектов ' + str(self.root)}: {rel}")
        return p

    def is_example(self, p: Path) -> bool:
        return bool(self.examples) and (p == self.examples or self.examples in p.parents)

    def _check_writable(self, p: Path) -> None:
        if self.is_example(p):
            raise ToolError(f"{self.rel(p)} — пример из репозитория, он только для чтения. "
                            "Скопируйте его в проекты: bb_copy_example.")

    def resolve(self, rel: str, suffix: str = "") -> Path:
        """Путь нового или любого файла. suffix дописывается, если имя без .json."""
        rel = str(rel or "").strip()
        if not rel:
            raise ToolError("не задан путь к файлу (path)")
        if suffix and not rel.endswith(".json") and not rel.endswith(suffix):
            rel += suffix
        if rel.startswith(EX):
            if not self.examples:
                raise ToolError("папки примеров (tools/breadboard/examples) нет")
            return self._inside(self.examples / rel[len(EX):], rel, self.examples)
        p = Path(rel).expanduser()
        return self._inside(p if p.is_absolute() else self.root / p, rel)

    def existing(self, rel: str) -> Path:
        """Путь существующего файла; «boards/pbit1» найдёт boards/pbit1.board.json."""
        base = self.resolve(rel)
        for cand in (base, Path(str(base) + ".json"), Path(str(base) + BOARD_SUFFIX),
                     Path(str(base) + SCHEM_SUFFIX)):
            if cand.is_file():
                return cand
        raise ToolError(f"нет файла «{rel}». Есть: {', '.join(self.list_files() + self.list_examples()) or '—'}")

    def rel(self, p: Path) -> str:
        if self.is_example(p):
            return EX + p.relative_to(self.examples).as_posix()
        try:
            return str(p.relative_to(self.root))
        except ValueError:
            return str(p)

    def read(self, p: Path) -> tuple[str, dict]:
        """(вид файла, нормализованные данные)."""
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ToolError(f"{self.rel(p)}: битый JSON ({e})") from e
        kind = M.file_kind(data)
        try:
            if kind == "board":
                return kind, M.normalize_board(data)
            if kind == "schematic":
                return kind, M.normalize_schematic(data)
        except M.ProjectError as e:
            raise ToolError(f"{self.rel(p)}: {e}") from e
        raise ToolError(f"{self.rel(p)}: это не макетка (pbit-board/2) и не схема (pbit-schematic/2)")

    def load(self, rel: str, want: str | None = None) -> tuple[Path, str, dict]:
        p = self.existing(rel)
        kind, data = self.read(p)
        if want and kind != want:
            what = {"board": "файл макетки (*.board.json)", "schematic": "файл схемы (*.schematic.json)"}[want]
            raise ToolError(f"{self.rel(p)} — это {kind}, а нужен {what}")
        return p, kind, data

    def context(self, p: Path, kind: str, data: dict) -> tuple[dict, dict, list[str]]:
        """(схема, {ссылка: макетка}, ошибки чтения макеток) — для проверки, цепей и картинок."""
        if kind == "board":
            s, boards = M.single_board_schematic(data)
            return s, boards, []
        boards, errs = M.resolve_boards(data, p.parent)
        return data, boards, errs

    def write(self, p: Path, data: dict) -> None:
        self._check_writable(p)
        old = p.read_text(encoding="utf-8") if p.exists() else None
        hist = self.history.setdefault(p, [])
        hist.append(old)
        del hist[:-50]
        self.write_text(p, dump(data))

    def write_text(self, p: Path, text: str) -> None:
        self._check_writable(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(p)

    def undo(self, rel: str) -> str:
        p = self.resolve(rel)
        if p not in self.history:
            try:
                p = self.existing(rel)
            except ToolError:
                pass
        hist = self.history.get(p)
        if not hist:
            raise ToolError(f"для {self.rel(p)} нечего отменять в этой сессии сервера")
        old = hist.pop()
        if old is None:
            p.unlink(missing_ok=True)
            return f"{self.rel(p)}: файл был создан в этой сессии — удалён"
        self.write_text(p, old)
        return f"{self.rel(p)}: возвращена предыдущая версия (осталось шагов отмены: {len(hist)})"

    def list_files(self) -> list[str]:
        out = []
        for p in sorted(self.root.rglob("*.json")):
            parts = p.relative_to(self.root).parts
            if p.is_file() and not any(x.startswith(".") for x in parts):
                out.append(str(p.relative_to(self.root)))
        return out

    def list_examples(self) -> list[str]:
        if not self.examples:
            return []
        return [EX + p.relative_to(self.examples).as_posix() for p in sorted(self.examples.rglob("*.json")) if p.is_file()]

    def schematics_using(self, board_path: Path):
        """[(путь схемы, схема, [id экземпляров этой макетки])] по всей папке проектов."""
        out = []
        for rel in self.list_files():
            p = self.root / rel
            try:
                kind, data = self.read(p)
            except ToolError:
                continue
            if kind != "schematic":
                continue
            iids = [i["id"] for i in data["instances"]
                    if isinstance(i.get("board"), str) and (p.parent / i["board"]).resolve() == board_path]
            if iids:
                out.append((p, data, iids))
        return out


def dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


# ====================================================================== помощники

def need(args: dict, key: str):
    v = args.get(key)
    if v is None or v == "":
        raise ToolError(f"не задан параметр {key}")
    return v


def check_id(s, what: str) -> str:
    s = str(s).strip()
    if not s or not M.ID_RE.match(s):
        raise ToolError(f"плохой {what} «{s}»: без точек, пробелов, «:» и «/»")
    return s


def hole(text) -> str:
    try:
        return M.norm_hole(str(text))
    except M.ProjectError as e:
        raise ToolError(str(e)) from e


def parse_pins(pins):
    """Ножки: список ["b1","b5"], словарь {"C":"d3",…} или строка как в редакторе
    ("b1 b5", "C:d3 B:d4 E:d5")."""
    if isinstance(pins, str):
        toks = [t for t in re.split(r"[\s,;]+", pins.strip()) if t]
        if toks and all(":" in t for t in toks):
            return {t.split(":", 1)[0]: hole(t.split(":", 1)[1]) for t in toks}
        return [hole(t) for t in toks]
    if isinstance(pins, dict):
        return {str(k): hole(v) for k, v in pins.items()}
    if isinstance(pins, list):
        return [hole(v) for v in pins]
    raise ToolError(f"не понимаю ножки {pins!r}")


def auto_id(board: dict, prefix: str) -> str:
    taken = {p.get("id") for p in board.get("parts", [])}
    n = 0
    for pid in taken:
        m = re.fullmatch(re.escape(prefix) + r"(\d+)", str(pid))
        if m:
            n = max(n, int(m.group(1)))
    n += 1
    while f"{prefix}{n}" in taken:
        n += 1
    return f"{prefix}{n}"


def build_part(board: dict, spec: dict) -> dict:
    kind = spec.get("kind")
    if kind not in M.PART_KINDS:
        raise ToolError(f"неизвестный вид детали «{kind}»; есть: {', '.join(M.PART_KINDS)}")
    pid = spec.get("id") or auto_id(board, M.PART_KINDS[kind].get("prefix", "X"))
    part = {"id": check_id(pid, "id детали"), "kind": kind}
    if kind == "dip":
        part["size"] = int(spec.get("size") or 8)
        part["pin1"] = hole(need(spec, "pin1"))
    elif kind == "esp32":
        part["preset"] = spec.get("preset") or "esp32_devkit_30"
        if part["preset"] not in M.MODULE_PRESETS:
            raise ToolError(f"нет пресета «{part['preset']}»; есть: {', '.join(M.MODULE_PRESETS)}")
        part["pin1"] = hole(need(spec, "pin1"))
    elif kind == "tag":
        part["at"] = hole(spec.get("at") or need(spec, "pins"))
        part["text"] = str(spec.get("text") or "")
    else:
        part["pins"] = parse_pins(need(spec, "pins"))
    for k, v in spec.items():  # value, model, label, color, right_col, sim и будущие поля
        if k not in part and k not in ("kind", "id", "size", "pin1", "at", "pins") and v not in (None, ""):
            part[k] = v
    if kind != "tag":
        try:
            M.part_legs(part)
        except M.ProjectError as e:
            raise ToolError(str(e)) from e
    return part


def legs_text(part: dict) -> str:
    if part.get("kind") == "tag":
        return f"at:{part.get('at')}"
    try:
        return " ".join(f"{n}:{h}" for n, h in M.part_legs(part))
    except M.ProjectError as e:
        return f"ОШИБКА {e}"


def apply_set(obj: dict, changes: dict, protected=("id",)) -> list[str]:
    done = []
    for k, v in (changes or {}).items():
        if k in protected:
            raise ToolError(f"поле {k} меняется отдельным параметром (new_id / new_name)")
        if v is None:
            if k in obj:
                del obj[k]
                done.append(f"−{k}")
        else:
            obj[k] = v
            done.append(f"{k}={json.dumps(v, ensure_ascii=False)}")
    return done


def rename_endpoints(s: dict, old: str, new: str, whole_instance: bool) -> int:
    """Чинит связи (одиночные и множественные) и ground.
    whole_instance: «old.*» → «new.*»; иначе ровно «old» → «new»."""
    n = 0

    def fix(ep):
        nonlocal n
        if not isinstance(ep, str):
            return ep
        if not whole_instance and ep == old:
            n += 1
            return new
        if whole_instance and ep.startswith(old + "."):
            n += 1
            return new + ep[len(old):]
        return ep

    for l in s.get("links", []):
        if isinstance(l.get("ends"), list):
            l["ends"] = [fix(e) for e in l["ends"]]
        else:
            l["from"], l["to"] = fix(l.get("from")), fix(l.get("to"))
    s["ground"] = [fix(g) for g in s.get("ground", [])]
    return n


def drop_endpoints(s: dict, pred) -> int:
    """Убирает концы, для которых pred(конец) истинно: одиночная связь удаляется целиком,
    из множественной уходит только этот конец (связь с <2 концами удаляется). Возвращает число правок."""
    n = 0
    keep = []
    for l in s.get("links", []):
        if isinstance(l.get("ends"), list):
            ends = [e for e in l["ends"] if not pred(e)]
            if len(ends) != len(l["ends"]):
                n += 1
            if len(ends) >= 2:
                l["ends"] = ends
                keep.append(l)
        elif pred(l.get("from")) or pred(l.get("to")):
            n += 1
        else:
            keep.append(l)
    s["links"] = keep
    s["ground"] = [g for g in s.get("ground", []) if not pred(g)]
    return n


def rot_of(a: dict, board: dict) -> int:
    """Поворот для картинки: явный rotation или orientation макетки."""
    if a.get("rotation") is not None:
        return int(a["rotation"])
    return int(board.get("orientation", 0) or 0)


def link_ends(l: dict) -> list[str]:
    if hasattr(M, "link_ends"):
        return M.link_ends(l)
    return [e for e in (l.get("from"), l.get("to")) if e]


def link_text(l: dict) -> str:
    if isinstance(l.get("ends"), list):
        return f"{l.get('name') or '(без имени)'}: " + " ↔ ".join(l["ends"])
    return f"{l.get('from')} ↔ {l.get('to')}"


def peer_map(s: dict) -> dict[str, list[str]]:
    return M.peer_labels(s) if hasattr(M, "peer_labels") else M.links_of(s)


def rename_variant_keys(board: dict, key: str, idk: str, old: str, new: str) -> int:
    """Переименовывает деталь/выход внутри патчей вариантов макетки."""
    n = 0
    for v in board.get("variants", []):
        patch = v.get(key) or {}
        if old in patch:
            obj_ = patch.pop(old)
            if isinstance(obj_, dict):
                obj_[idk] = new
            patch[new] = obj_
            v[key] = patch
            n += 1
    return n


def effective_board(board: dict, variant: str | None) -> dict:
    if not variant:
        return board
    try:
        return M.apply_variant(board, variant)
    except M.ProjectError as e:
        raise ToolError(str(e)) from e


def free_position(s: dict, boards: dict) -> list[float]:
    """Место справа от всех экземпляров схемы."""
    step = getattr(R, "P", 18.0)
    peers = M.links_of(s)
    right, top = None, 0.0
    for inst in s.get("instances", []):
        b = M.board_of(inst, boards)
        if b is None:
            continue
        tf = R.instance_tf(inst, b, peers)
        x1 = tf.ox + tf.size[0]
        right = x1 if right is None else max(right, x1)
        top = min(top, tf.oy)
    if right is None:
        return [0, 0]
    return [round((right + 4 * step) / (step / 2)) * (step / 2), top]


# ====================================================================== картинка

def svg_to_png(svg: str, width: int = 1600) -> bytes | None:
    try:
        cairosvg = importlib.import_module("cairosvg")
        return cairosvg.svg2png(bytestring=svg.encode("utf-8"), output_width=width)
    except Exception:  # noqa: BLE001
        pass
    for cmd in (["rsvg-convert", "-w", str(width), "-f", "png"],
                ["inkscape", "--pipe", "--export-type=png", f"--export-width={width}", "--export-filename=-"],
                ["magick", "-density", "150", "svg:-", "png:-"],
                ["convert", "-density", "150", "svg:-", "png:-"]):
        if shutil.which(cmd[0]):
            try:
                r = subprocess.run(cmd, input=svg.encode("utf-8"), capture_output=True, timeout=60)
                if r.returncode == 0 and r.stdout.startswith(b"\x89PNG"):
                    return r.stdout
            except (OSError, subprocess.TimeoutExpired):
                continue
    return None


# ====================================================================== карта макетки

def board_map(board: dict, iid: str, hole_net: dict, peers: dict) -> str:
    """Текстовая карта макетки: в каждом отверстии id детали, справа цепи полос и выходы."""
    rows = int(board.get("rows", 30))
    rails = bool(board.get("rails", True))
    occ: dict[str, list[str]] = {}
    for p in board.get("parts", []):
        try:
            if p.get("kind") == "tag":
                occ.setdefault(p.get("at", ""), []).append("#" + str(p.get("id")))
                continue
            for _, h in M.part_legs(p):
                occ.setdefault(h, []).append(str(p.get("id")))
        except M.ProjectError:
            continue
    ports_by_row: dict[int, list[str]] = {}
    for port in board.get("ports", []):
        try:
            col, row = M.split_hole(port["hole"])
        except (M.ProjectError, KeyError):
            continue
        s = f"@{port['name']}({col}"
        if port.get("dir"):
            s += f",{port['dir']}"
        if port.get("control"):
            s += ",упр"
        s += ")"
        link = peers.get(f"{iid}.{port['name']}")
        if link:
            s += "⇄" + "/".join(link).replace(" ", "")
        ports_by_row.setdefault(row, []).append(s)

    W = 5

    def cell(h):
        who = occ.get(h)
        if not who:
            return "·".center(W)
        s = who[0] if len(who) == 1 else "*" + str(len(who))
        return s[:W].center(W)

    rl = ["L+", "L-"] if rails else []
    rr = ["R+", "R-"] if rails else []
    L, Rc = M.MAIN_COLS[:5], M.MAIN_COLS[5:]
    head = ("ряд " + "".join(c.center(W) for c in rl) + "│" + "".join(c.center(W) for c in L) + "│"
            + "".join(c.center(W) for c in Rc) + "│" + "".join(c.center(W) for c in rr)
            + "  цепь a–e / f–j   выходы")
    lines = [f"Макетка {board.get('id')}{(' вариант ' + board['variant']) if board.get('variant') else ''} «{board.get('title', '')}»: {rows} рядов, шины "
             f"{'есть' if rails else 'нет'}{', разрезаны посередине' if board.get('split_rails') else ''}.",
             "В клетке id детали, *N — N ножек в одном отверстии, #T — метка, · — пусто.", head]
    for r in range(1, rows + 1):
        s = (f"{r:>3} " + "".join(cell(f"{c}{r}") for c in rl) + "│" + "".join(cell(f"{c}{r}") for c in L)
             + "│" + "".join(cell(f"{c}{r}") for c in Rc) + "│" + "".join(cell(f"{c}{r}") for c in rr))
        s += f"  {hole_net.get(f'{iid}:a{r}', '-')} / {hole_net.get(f'{iid}:f{r}', '-')}"
        if r in ports_by_row:
            s += "   " + " ".join(ports_by_row[r])
        lines.append(s.rstrip())
    if rails:
        rn = []
        for c in M.RAILS:
            t = f"{c}: {hole_net.get(f'{iid}:{c}1', '-')}"
            if board.get("split_rails"):
                t += f" / {hole_net.get(f'{iid}:{c}{rows}', '-')}"
            rn.append(t)
        lines.append("Шины (цепь): " + "; ".join(rn))
    lines += ["", "Детали:"]
    for p in board.get("parts", []):
        extra = " ".join(str(p[k]) for k in ("value", "model", "preset", "label") if p.get(k))
        if p.get("kind") == "tag":
            lines.append(f"  {p.get('id')} метка в {p.get('at')}: {p.get('text', '')}")
        else:
            lines.append(" ".join(x for x in (f"  {p.get('id')}", p.get("kind"), extra, f"[{legs_text(p)}]") if x))
    return "\n".join(lines)


def net_members(s: dict, boards: dict) -> tuple[dict, dict[str, list[str]]]:
    """(нетлист, {имя цепи: что к ней подключено})."""
    nl = M.netlist(s, boards)
    hole_net = nl.get("hole_net", {})
    out: dict[str, list[str]] = {}
    peers = M.links_of(s)
    for inst in s.get("instances", []):
        b = M.board_of(inst, boards)
        if b is None:
            continue
        iid = inst["id"]
        for p in b.get("parts", []):
            if p.get("kind") == "tag":
                continue
            try:
                legs = M.part_legs(p)
            except M.ProjectError:
                continue
            for name, h in legs:
                net = hole_net.get(f"{iid}:{h}")
                if net is not None:
                    out.setdefault(net, []).append(f"{iid}/{p.get('id')}.{name} @{h} ({p.get('kind')})")
        for port in b.get("ports", []):
            net = hole_net.get(f"{iid}:{port.get('hole')}")
            if net is not None:
                link = peers.get(f"{iid}.{port.get('name')}")
                out.setdefault(net, []).append(f"{iid}.{port.get('name')} (выход @{port.get('hole')}"
                                               + (f", связан с {', '.join(link)}" if link else "") + ")")
    return nl, out


# ====================================================================== справка

def guide_text(bb_home: Path) -> str:
    kinds = []
    for k, d in M.PART_KINDS.items():
        pins = d.get("pins")
        names = M.DEFAULT_PIN_NAMES.get(k)
        if k == "tag":
            pin_s = "at + text"
        elif k == "dip":
            pin_s = "size + pin1"
        elif k == "esp32":
            pin_s = "preset + pin1 (+ right_col)"
        else:
            pin_s = f"pins: {pins} ножки" + (f" ({', '.join(names)})" if names else "")
        kinds.append(f"  {k:<11} {d.get('title', '')}: {pin_s}; префикс id {d.get('prefix', '')}")
    presets = []
    for k, d in M.MODULE_PRESETS.items():
        presets.append(f"  {k}: {d.get('title', '')}\n    левый столбец (вниз от pin1): {' '.join(d.get('left', []))}\n"
                       f"    правый столбец (right_col): {' '.join(d.get('right', []))}"
                       + (f"\n    соединены внутри: {d.get('bus')}" if d.get("bus") else ""))
    dirs = ", ".join(f"{k or '(пусто)'} — {v['title']}" for k, v in getattr(M, "PORT_DIRS", {}).items())
    fmt = ""
    fm = bb_home / "FORMAT.md"
    if fm.is_file():
        txt = fm.read_text(encoding="utf-8")
        a = txt.find("## Макетка")
        z = txt.find("## Python API")
        if a >= 0:
            fmt = txt[a:z if z > a else None].strip()
    return f"""Макетки p-bit через MCP. Файлы: макетка *.board.json ({M.BOARD_FORMAT}),
схема *.schematic.json ({M.SCHEMATIC_FORMAT}). Пути — относительно папки проектов; макетки
принято класть в boards/.

КАК УСТРОЕНА МАКЕТКА
Столбцы слева направо: L+ L− a b c d e | f g h i j R+ R−. Ряды 1…rows сверху вниз.
Отверстие: буква столбца + ряд (a1, j30) или шина (L+5, L-5, R+5, R-5).
Электрически: a–e одного ряда — одна полоса, f–j того же ряда — другая (через канавку не
соединены). Каждая шина — одна цепь на всю длину (две половины при split_rails).
Две ножки одной детали в одной полосе = деталь закорочена (ошибка разводки).
DIP: pin1 в a–e → выемка вверху, ножки 1…n/2 идут вниз по столбцу, остальные — вверх по
зеркальному (e↔f, d↔g …). Обычно pin1 = e<ряд>, тогда ножки n/2+1…n в f.
ESP32 — деталь kind "esp32" на своей макетке: левые выводы вниз от pin1, правые — в столбце
right_col с того же ряда. Его GPIO выводят на выходы макетки (ports), а связи с p-битами — в схеме.

ВИДЫ ДЕТАЛЕЙ (kind)
{chr(10).join(kinds)}
Необязательные поля: value (100к, 4,7мк, 9,3 В), model (LM358, 2N3904), label, color (#rrggbb), sim.

ПРЕСЕТЫ ESP32
{chr(10).join(presets)}

ВЫХОДЫ МАКЕТКИ (ports): name, hole, dir ({dirs}), control (управляющий: виден у блока),
color, style (tag|dot), label_side (left|right), note.

ВАРИАНТЫ МАКЕТКИ (variants[] в том же файле): {{id, title, parts: {{id: деталь|null}},
ports: {{имя: выход|null}}}} — только отличия от базовой (null удаляет). bb_set_variant,
bb_remove_variant, bb_detach_variant (в отдельный файл). Читающие инструменты принимают variant.

СХЕМА: instances — экземпляры макеток (id, board = путь к .board.json относительно схемы,
position [x, y] px, шаг 18 px; rotation; view full|block|simple; variant). links — одиночные
{{"from": "P1.OUT", "to": "ESP.IO34"}} и множественные {{"name": "GND", "ends": ["ESP.GND",
"P1.GND", "P2.GND"]}} для общих шин (земля, питание). ground — выходы, чья цепь = 0;
пусто = все выходы с dir "gnd". Одна макетка может стоять в схеме много раз (P1, P2 из
pbit1.board.json); правка макетки меняет все экземпляры. bb_copy_instance добавляет копию во
все множественные связи оригинала.

ПОРЯДОК РАБОТЫ
1. bb_list_files, bb_get — что есть (примеры @examples/… только читаются; bb_copy_example копирует их в проекты); bb_board_map — карта занятых отверстий и цепей по рядам.
2. Макетка: bb_create_board → bb_add_parts (пачкой) → bb_set_port → (по желанию) bb_set_block —
   как она выглядит блоком на схеме.
3. Схема: bb_create_schematic → bb_add_instance → bb_connect (питание и землю — одной
   множественной связью: name + ends).
4. Проверка: bb_validate, bb_inspect_net (что сидит в цепи), bb_netlist (SPICE),
   bb_render (SVG; preview=true — ещё PNG, чтобы посмотреть самому).
Правка, которая добавляет ошибки проверки, не сохраняется (если не передать force=true).
Переименование/удаление выхода чинит связи во всех схемах папки. bb_undo откатывает правку.
Если редактор открыт в браузере, после правок файл в нём нужно открыть заново.

{fmt}
"""


# ====================================================================== регистрация

P_PATH = {"type": "string", "description": "файл относительно папки проектов (расширение можно не писать)"}
P_BOARD_PATH = {"type": "string", "description": "файл макетки, например boards/pbit1.board.json"}
P_SCHEM_PATH = {"type": "string", "description": "файл схемы, например two_pbits.schematic.json"}
P_INST = {"type": "string", "description": "id экземпляра в схеме (P1, ESP…)"}
P_VARIANT = {"type": "string", "description": "для файла макетки: id варианта (без него — базовая макетка)"}
P_FORCE = {"type": "boolean", "description": "сохранить, даже если появятся ошибки проверки", "default": False}
P_XY = {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}
PART_SPEC = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "description": "wire, resistor, capacitor, diode, led, pot, transistor, dip, source, esp32, tag"},
        "id": {"type": "string", "description": "id детали; без него выдаётся следующий (R7, J12…)"},
        "pins": {"description": "ножки: [\"b1\",\"b5\"], {\"C\":\"d3\",\"B\":\"d4\",\"E\":\"d5\"} или строка \"b1 b5\"",
                 "anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "object"}, {"type": "string"}]},
        "pin1": {"type": "string", "description": "dip/esp32: отверстие ножки 1"},
        "size": {"type": "integer", "description": "dip: число ножек (8, 14, 16…)"},
        "preset": {"type": "string", "description": "esp32: esp32_devkit_30 / esp32_devkit_38"},
        "right_col": {"type": "string", "description": "esp32: столбец правых выводов (по умолчанию зеркальный)"},
        "at": {"type": "string", "description": "tag: отверстие"},
        "text": {"type": "string", "description": "tag: надпись"},
        "value": {"type": "string"}, "model": {"type": "string"},
        "label": {"type": "string"}, "color": {"type": "string"},
        "sim": {"type": "object", "description": "параметры для симуляции"},
    },
    "required": ["kind"],
}
PORT_DIR_ENUM = ["in", "out", "io", "power", "gnd", ""]


def obj(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def register(srv: Server, store: Store, bb_home: Path) -> None:

    def report_of(p: Path, kind: str, data: dict):
        s, boards, errs = store.context(p, kind, data)
        rep = M.validate_board(data) if kind == "board" else M.validate_schematic(s, boards)
        rep.errors[0:0] = errs
        return rep

    def mutate(args: dict, want: str, fn, create: dict | None = None, path_key: str = "path"):
        """Загрузить → fn(data, p) → проверить → записать. create — данные нового файла."""
        if create is not None:
            suffix = BOARD_SUFFIX if want == "board" else SCHEM_SUFFIX
            p = store.resolve(need(args, path_key), suffix)
            kind, data = want, create
            before = M.Report()
        else:
            p, kind, data = store.load(need(args, path_key), want)
            store._check_writable(p)
            before = report_of(p, kind, data)
        done = fn(data, p)
        try:
            data = M.normalize_board(data) if kind == "board" else M.normalize_schematic(data)
        except M.ProjectError as e:
            raise ToolError(str(e)) from e
        after = report_of(p, kind, data)
        new_err = [e for e in after.errors if e not in before.errors]
        new_warn = [w for w in after.warnings if w not in before.warnings]
        if new_err and not args.get("force"):
            raise ToolError("изменение НЕ сохранено, после него появятся ошибки:\n- " + "\n- ".join(new_err)
                            + "\nИсправьте параметры или передайте force=true.")
        store.write(p, data)
        res = {"saved": store.rel(p), "done": done,
               "errors_total": len(after.errors), "warnings_total": len(after.warnings)}
        if new_warn:
            res["new_warnings"] = new_warn
        if new_err:
            res["new_errors"] = new_err
        return res

    def ctx_for(a: dict):
        """Схема и макетки для инструментов чтения; с instance — ещё макетка этого экземпляра."""
        p, kind, data = store.load(need(a, "path"))
        s, boards, errs = store.context(p, kind, data)
        if kind == "board" and a.get("variant"):
            s, boards = M.single_board_schematic(effective_board(data, a["variant"]))
        return p, kind, data, s, boards, errs

    def pick_instance(s: dict, boards: dict, kind: str, iid: str | None):
        if kind == "board":
            inst = s["instances"][0]
        else:
            if not iid:
                ids = [i["id"] for i in s["instances"]]
                raise ToolError(f"это схема — укажите instance ({', '.join(ids) or 'экземпляров нет'})")
            inst = M.find_instance(s, iid)
            if inst is None:
                raise ToolError(f"нет экземпляра «{iid}»; есть: {', '.join(i['id'] for i in s['instances'])}")
        b = M.board_of(inst, boards)
        if b is None:
            raise ToolError(f"{inst['id']}: не читается макетка «{inst.get('board')}»")
        return inst, b

    # ---------------------------------------------------------------- чтение
    @srv.tool("bb_guide", "Справка по макеткам и схемам: отверстия, виды деталей и их ножки, ESP32, выходы, "
              "связи, порядок работы. Прочитайте перед первой правкой.", obj({}), read_only=True)
    def _guide(a):
        return guide_text(bb_home)

    @srv.tool("bb_list_files", "Файлы папки проектов: макетки (детали, выходы) и схемы (экземпляры, связи).",
              obj({}), read_only=True)
    def _list(a):
        out = []
        for rel in store.list_files() + store.list_examples():
            p = store.resolve(rel)
            try:
                kind, d = store.read(p)
            except ToolError as e:
                out.append({"path": rel, "error": str(e)})
                continue
            if kind == "board":
                out.append({"path": rel, "kind": "board", "id": d["id"], "title": d.get("title", ""),
                            "rows": d.get("rows"), "parts": len(d["parts"]),
                            "ports": [pt.get("name") for pt in d["ports"]],
                            "variants": [f"{v.get('id')}: {v.get('title', '')}" for v in d.get("variants", [])]})
            else:
                out.append({"path": rel, "kind": "schematic", "name": d.get("name", ""),
                            "instances": [f"{i['id']} ← {i.get('board') if isinstance(i.get('board'), str) else '(встроена)'}"
                                          for i in d["instances"]],
                            "instances_variants": {i["id"]: i["variant"] for i in d["instances"] if i.get("variant")},
                            "links": [link_text(l) for l in d["links"]]})
        try:
            mod = importlib.import_module("bbkit.server")
            dirs = mod.list_dirs(mod.State(store.root)) if hasattr(mod, "list_dirs") else []
        except ImportError:
            dirs = []
        return {"dir": str(store.root), "dirs": dirs, "files": out,
                "note": "файлы с @examples/ — примеры из репозитория, только для чтения (bb_copy_example копирует)"}

    @srv.tool("bb_get", "Содержимое файла макетки или схемы (JSON после нормализации) и результат проверки. "
              "Для схемы ещё и сводка выходов каждого экземпляра.",
              obj({"path": P_PATH}, ["path"]), read_only=True)
    def _get(a):
        p, kind, data, s, boards, errs = ctx_for(a)
        res = {"path": store.rel(p), "kind": kind, "data": data, "report": report_of(p, kind, data).as_dict()}
        if kind == "schematic":
            res["instance_ports"] = {i["id"]: [f"{pt.get('name')}({pt.get('dir', '')})" for pt in
                                               (M.board_of(i, boards) or {}).get("ports", [])]
                                     for i in s["instances"]}
        return res

    @srv.tool("bb_board_map", "Текстовая карта макетки: что стоит в каждом отверстии, имя цепи каждой полосы "
              "по рядам, выходы (и с чем связаны) и детали с ножками. Удобно искать свободные ряды и проверять "
              "разводку. path — файл макетки или схема + instance.",
              obj({"path": P_PATH, "variant": P_VARIANT, "instance": P_INST}, ["path"]), read_only=True)
    def _map(a):
        p, kind, data, s, boards, errs = ctx_for(a)
        inst, b = pick_instance(s, boards, kind, a.get("instance"))
        nl = M.netlist(s, boards)
        return board_map(b, inst["id"], nl.get("hole_net", {}), peer_map(s))

    @srv.tool("bb_validate", "Проверка макетки или схемы: ошибки (деталь вне макетки, связь на несуществующий "
              "выход…) и предупреждения (две ножки в одном отверстии, деталь закорочена…).",
              obj({"path": P_PATH}, ["path"]), read_only=True)
    def _validate(a):
        p, kind, data = store.load(need(a, "path"))
        return report_of(p, kind, data).as_dict()

    @srv.tool("bb_inspect_net", "Что подключено к цепи: по имени цепи (net) или по отверстию (hole; в схеме "
              "ещё instance). Без них — все цепи с участниками.",
              obj({"path": P_PATH, "variant": P_VARIANT, "net": {"type": "string"}, "instance": P_INST,
                   "hole": {"type": "string", "description": "отверстие, например d4 или L-3"}}, ["path"]),
              read_only=True)
    def _net(a):
        p, kind, data, s, boards, errs = ctx_for(a)
        nl, members = net_members(s, boards)
        net = a.get("net")
        if a.get("hole"):
            inst, b = pick_instance(s, boards, kind, a.get("instance"))
            h = hole(a["hole"])
            if not M.hole_exists(b, h):
                raise ToolError(f"отверстия {h} нет на макетке {b.get('id')}")
            net = nl["hole_net"].get(f"{inst['id']}:{h}")
            if net is None:
                return {"hole": h, "strip": M.strip_of(h, b), "net": None, "note": "полоса пустая"}
        if net:
            if net not in members:
                raise ToolError(f"нет цепи «{net}»; есть: {', '.join(sorted(members))}")
            return {"net": net, "members": members[net]}
        return {"nets": members}

    @srv.tool("bb_netlist", "Электрические цепи (JSON) или SPICE-нетлист (spice=true) макетки или схемы. "
              "С output файл ещё и записывается в папку проектов.",
              obj({"path": P_PATH, "variant": P_VARIANT, "spice": {"type": "boolean", "default": False},
                   "output": {"type": "string", "description": "куда записать, относительно папки проектов"}},
                  ["path"]))
    def _netlist(a):
        p, kind, data, s, boards, errs = ctx_for(a)
        if a.get("spice"):
            text = M.to_spice(s, boards)
        else:
            nl = M.netlist(s, boards)
            text = json.dumps({"nets": nl["nets"], "parts": nl["parts"]}, ensure_ascii=False, indent=1)
        if a.get("output"):
            out = store.resolve(a["output"])
            store.write_text(out, text)
            return f"записано: {store.rel(out)}\n\n{text}"
        return text

    @srv.tool("bb_render", "Рисует SVG тем же кодом, что и редактор. Файл макетки (или схема + instance) → "
              "лист сборки (4 панели + спецификация); схема → общий вид экземпляров со связями. Пишет SVG в "
              "папку проектов; preview=true вернёт ещё PNG (нужен cairosvg или rsvg-convert).",
              obj({"path": P_PATH, "variant": P_VARIANT, "instance": P_INST,
                   "panels": {"type": "string", "default": "classic",
                              "description": "classic — 4 панели; single — одна; layers — по панели на каждый слой "
                                             "сборки + «всё вместе»; layer:N — только N-й слой (собранные бледно)"},
                   "rotation": {"type": "integer", "enum": [0, 90, 180, 270],
                                "description": "поворот листа/блока; по умолчанию orientation макетки"},
                   "output": {"type": "string", "description": "имя SVG; по умолчанию рядом с исходным файлом"},
                   "block": {"type": "string", "enum": ["all", "block", "simple"],
                             "description": "нарисовать макетку блоком, как на схеме (all — со всеми выходами)"},
                   "preview": {"type": "boolean", "default": False},
                   "width": {"type": "integer", "default": 1600, "description": "ширина PNG, px"}},
                  ["path"]))
    def _render(a):
        p, kind, data, s, boards, errs = ctx_for(a)
        stem = p.name.split(".")[0]
        if a.get("block") and (kind == "board" or a.get("instance")):
            inst, b = pick_instance(s, boards, kind, a.get("instance"))
            if not hasattr(R, "render_block_preview"):
                raise ToolError("в этой версии bbkit нет превью блока")
            svg = R.render_block_preview(b, a["block"], rotation=rot_of(a, b))
            default = f"{stem}_{inst['id'] if kind != 'board' else ''}block_{a['block']}.svg".replace("__", "_")
        elif kind == "board" or a.get("instance"):
            inst, b = pick_instance(s, boards, kind, a.get("instance"))
            svg = R.render_board_sheet(b, panels=a.get("panels") or "classic", rotation=rot_of(a, b))
            default = (f"{stem}{'_' + a['variant'] if a.get('variant') else ''}_sheet.svg" if kind == "board"
                       else f"{stem}_{inst['id']}_sheet.svg")
        else:
            svg = R.render_schematic(s, boards)
            default = f"{stem}_schematic.svg"
        out = store.resolve(a.get("output") or (default if store.is_example(p) else store.rel(p.parent / default)), ".svg")
        store.write_text(out, svg)
        text = f"SVG записан: {out} ({len(svg) // 1024} КБ)"
        if not a.get("preview"):
            return text
        png = svg_to_png(svg, int(a.get("width") or 1600))
        if png is None:
            return text + "\nPNG не сделать: нет ни cairosvg (pip install cairosvg), ни rsvg-convert (apt install librsvg2-bin)."
        return {"_mcp_content": [{"type": "text", "text": text},
                                 {"type": "image", "mimeType": "image/png",
                                  "data": base64.b64encode(png).decode("ascii")}]}

    # ---------------------------------------------------------------- общие правки
    @srv.tool("bb_copy_example", "Копирует пример из репозитория (@examples/…) в папку проектов, ничего не "
              "перезаписывая: схема — в свою папку вместе с макетками, макетка — в <to_dir>/boards/. "
              "Возвращает путь копии, её дальше можно править.",
              obj({"path": {"type": "string", "description": "пример, например @examples/two_pbits.schematic.json"},
                   "to_dir": {"type": "string", "description": "для макетки: папка схемы, куда её добавляют (по умолчанию корень)"}},
                  ["path"]))
    def _copy_example(a):
        rel = str(need(a, "path"))
        if not rel.startswith(EX):
            rel = EX + rel
        store.existing(rel)  # понятная ошибка, если такого примера нет
        try:
            srv_mod = importlib.import_module("bbkit.server")
            state = srv_mod.State(store.root)
            if not hasattr(srv_mod, "copy_example"):
                raise AttributeError
        except (ImportError, AttributeError) as e:
            raise ToolError("в этой версии bbkit нет copy_example") from e
        try:
            res = srv_mod.copy_example(state, store.rel(store.existing(rel)), a.get("to_dir") or "")
        except (ValueError, PermissionError, M.ProjectError) as e:
            raise ToolError(str(e)) from e
        return res

    def server_mod():
        try:
            return importlib.import_module("bbkit.server")
        except ImportError as e:
            raise ToolError(f"не импортируется bbkit.server: {e}") from e

    def server_call(name: str, *args):
        mod = server_mod()
        fn = getattr(mod, name, None)
        if fn is None:
            raise ToolError(f"в этой версии bbkit нет {name}()")
        try:
            return fn(mod.State(store.root), *args)
        except (ValueError, PermissionError, OSError, M.ProjectError) as e:
            raise ToolError(str(e)) from e

    @srv.tool("bb_rename", "Переименовывает или переносит файл макетки/схемы или целую папку внутри папки проектов. "
              "Ничего не перезаписывает; ссылки instance.board во всех схемах обновляются (и на перенесённые "
              "макетки, и у перенесённых схем). Отменяется обратным переименованием (не bb_undo).",
              obj({"from": {"type": "string", "description": "текущий файл или папка"},
                   "to": {"type": "string", "description": "новое имя/путь, например boards/amp2 (у файла расширение допишется)"}},
                  ["from", "to"]))
    def _rename(a):
        frm = str(need(a, "from")).strip().strip("/")
        to = str(need(a, "to"))
        if frm.startswith(EX) or to.startswith(EX):
            raise ToolError("примеры не переименовываются (сначала bb_copy_example)")
        d = store.resolve(frm)
        if d.is_dir():
            rel = store.rel(d)
        else:
            rel = store.rel(store.existing(frm))
        return server_call("rename_file", rel, to)

    @srv.tool("bb_mkdir", "Создаёт папку в папке проектов (например, для отдельной схемы с её макетками).",
              obj({"path": {"type": "string"}}, ["path"]))
    def _mkdir(a):
        rel = str(need(a, "path")).strip().strip("/")
        store.resolve(rel)  # проверка «внутри папки проектов»
        return server_call("make_dir", rel)

    @srv.tool("bb_rmdir", "Удаляет ПУСТУЮ папку в папке проектов.", obj({"path": {"type": "string"}}, ["path"]))
    def _rmdir(a):
        rel = str(need(a, "path")).strip().strip("/")
        store.resolve(rel)
        return server_call("remove_dir", rel)

    @srv.tool("bb_save_file", "Записывает файл макетки или схемы целиком (для крупных правок: bb_get → поменять → "
              "сохранить). data — объект в формате pbit-board/2 или pbit-schematic/2.",
              obj({"path": P_PATH, "data": {"type": "object"}, "force": P_FORCE}, ["path", "data"]))
    def _save(a):
        kind = M.file_kind(a["data"])
        if kind not in ("board", "schematic"):
            raise ToolError("data — не макетка и не схема (нужны поля format/parts или instances)")
        suffix = BOARD_SUFFIX if kind == "board" else SCHEM_SUFFIX
        p = store.resolve(need(a, "path"), suffix)
        try:
            data = M.normalize_board(a["data"]) if kind == "board" else M.normalize_schematic(a["data"])
        except M.ProjectError as e:
            raise ToolError(str(e)) from e
        rep = report_of(p, kind, data)
        if rep.errors and not a.get("force"):
            raise ToolError("НЕ сохранено, ошибки проверки:\n- " + "\n- ".join(rep.errors))
        store.write(p, data)
        return {"saved": store.rel(p), "kind": kind, **rep.as_dict()}

    @srv.tool("bb_undo", "Откатывает последнюю правку файла, сделанную через этот сервер (в текущей сессии).",
              obj({"path": P_PATH}, ["path"]))
    def _undo(a):
        return store.undo(need(a, "path"))

    # ---------------------------------------------------------------- макетка
    @srv.tool("bb_create_board", "Создаёт файл макетки (*.board.json, обычно в boards/).",
              obj({"path": P_BOARD_PATH, "id": {"type": "string", "description": "id макетки; по умолчанию имя файла"},
                   "title": {"type": "string"}, "description": {"type": "string", "description": "подзаголовок листа"},
                   "rows": {"type": "integer", "default": 30}, "rails": {"type": "boolean", "default": True},
                   "orientation": {"type": "integer", "enum": [0, 90, 180, 270],
                                   "description": "как макетка повёрнута в редакторе и у новых экземпляров"},
                   "split_rails": {"type": "boolean", "default": False},
                   "notes": {"type": "array", "items": {"type": "string"}},
                   "overwrite": {"type": "boolean", "default": False}}, ["path"]))
    def _create_board(a):
        p = store.resolve(need(a, "path"), BOARD_SUFFIX)
        if p.exists() and not a.get("overwrite"):
            raise ToolError(f"{store.rel(p)} уже есть (overwrite=true, чтобы заменить)")
        bid = check_id(a.get("id") or p.name.split(".")[0], "id макетки")
        b = M.new_board(bid, int(a.get("rows") or 30), a.get("title") or "")
        for k in ("description", "rails", "split_rails", "notes", "orientation"):
            if a.get(k) is not None:
                b[k] = a[k]
        return mutate(a, "board", lambda d, _p: f"макетка {bid}, {d['rows']} рядов", create=b)

    @srv.tool("bb_update_board", "Меняет поля макетки: title, description, rows, rails, split_rails, orientation, notes, id… "
              "(null удаляет поле). Детали и выходы — своими инструментами.",
              obj({"path": P_BOARD_PATH, "set": {"type": "object"}, "force": P_FORCE}, ["path", "set"]))
    def _upd_board(a):
        def fn(b, _p):
            ch = dict(a.get("set") or {})
            if "parts" in ch or "ports" in ch:
                raise ToolError("детали и выходы меняются bb_add_parts / bb_update_part / bb_set_port")
            if "id" in ch:
                ch["id"] = check_id(ch["id"], "id макетки")
            return ", ".join(apply_set(b, ch, protected=())) or "ничего не менялось"
        return mutate(a, "board", fn)

    @srv.tool("bb_set_block", "Как макетка выглядит блоком на схеме (виды block/simple): shape (rect, chip, round, "
              "module), width (4…60 шагов), fill, label, sides {выход: left|right|top|bottom|auto} (сливается с "
              "записанным; null у выхода убирает его), order [выходы]. clear=true удаляет block целиком. "
              "Посмотреть: bb_render(block=\"all\", preview=true).",
              obj({"path": P_BOARD_PATH, "shape": {"type": "string", "enum": ["rect", "chip", "round", "module"]},
                   "width": {"type": "number"}, "fill": {"type": "string"}, "label": {"type": "string"},
                   "sides": {"type": "object"}, "order": {"type": "array", "items": {"type": "string"}},
                   "clear": {"type": "boolean", "default": False}, "force": P_FORCE}, ["path"]))
    def _set_block(a):
        def fn(b, _p):
            if a.get("clear"):
                b.pop("block", None)
                return "block удалён"
            blk = dict(b.get("block") or {})
            done = []
            for k in ("shape", "width", "fill", "label", "order"):
                if a.get(k) is not None:
                    if a[k] == "":
                        blk.pop(k, None)
                    else:
                        blk[k] = a[k]
                    done.append(k)
            if a.get("sides") is not None:
                names = set(M.port_names(b))
                sides = dict(blk.get("sides") or {})
                for port, side in a["sides"].items():
                    if port not in names:
                        raise ToolError(f"нет выхода «{port}»; есть: {', '.join(sorted(names))}")
                    if side is None:
                        sides.pop(port, None)
                    else:
                        sides[port] = side
                blk["sides"] = sides
                done.append("sides")
            for port in blk.get("order") or []:
                if port not in M.port_names(b):
                    raise ToolError(f"в order нет такого выхода «{port}»")
            b["block"] = blk
            return f"block: {json.dumps(blk, ensure_ascii=False)}"
        return mutate(a, "board", fn)

    @srv.tool("bb_add_parts", "Ставит детали на макетку (одну или пачкой). Каждая: kind + ножки (pins; у dip — "
              "pin1 и size; у esp32 — preset, pin1, right_col; у tag — at и text) + value/model/label/color. "
              "id можно не задавать.",
              obj({"path": P_BOARD_PATH, "parts": {"type": "array", "items": PART_SPEC, "minItems": 1},
                   "force": P_FORCE}, ["path", "parts"]))
    def _add_parts(a):
        def fn(b, _p):
            added = []
            for spec in a["parts"]:
                part = build_part(b, spec)
                if any(x.get("id") == part["id"] for x in b["parts"]):
                    raise ToolError(f"деталь «{part['id']}» уже есть")
                b["parts"].append(part)
                added.append(f"{part['id']} ({part['kind']}: {legs_text(part)})")
            return "добавлены: " + "; ".join(added)
        return mutate(a, "board", fn)

    @srv.tool("bb_update_part", "Меняет деталь: set с полями (pins, pin1, size, preset, right_col, at, text, value, "
              "model, label, color, sim; null удаляет поле), new_id переименовывает.",
              obj({"path": P_BOARD_PATH, "part": {"type": "string", "description": "id детали"},
                   "set": {"type": "object"}, "new_id": {"type": "string"}, "force": P_FORCE}, ["path", "part"]))
    def _upd_part(a):
        def fn(b, _p):
            part = next((x for x in b["parts"] if x.get("id") == a["part"]), None)
            if part is None:
                raise ToolError(f"нет детали «{a['part']}»; есть: {', '.join(str(x.get('id')) for x in b['parts'])}")
            ch = dict(a.get("set") or {})
            if ch.get("pins") is not None:
                ch["pins"] = parse_pins(ch["pins"])
            for k in ("pin1", "at"):
                if ch.get(k):
                    ch[k] = hole(ch[k])
            if "kind" in ch and ch["kind"] not in M.PART_KINDS:
                raise ToolError(f"неизвестный вид «{ch['kind']}»")
            done = apply_set(part, ch)
            if a.get("new_id"):
                new = check_id(a["new_id"], "id детали")
                if any(x.get("id") == new for x in b["parts"]):
                    raise ToolError(f"«{new}» уже есть")
                done.append(f"id {part['id']}→{new}")
                nv = rename_variant_keys(b, "parts", "id", part["id"], new)
                if nv:
                    done.append(f"вариантов исправлено: {nv}")
                part["id"] = new
            return f"{part['id']}: " + (", ".join(done) or "ничего не менялось") + f" [{legs_text(part)}]"
        return mutate(a, "board", fn)

    @srv.tool("bb_remove_parts", "Убирает детали с макетки по id.",
              obj({"path": P_BOARD_PATH, "parts": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                   "force": P_FORCE}, ["path", "parts"]))
    def _rm_parts(a):
        def fn(b, _p):
            ids = set(a["parts"])
            missing = ids - {x.get("id") for x in b["parts"]}
            if missing:
                raise ToolError(f"нет деталей: {', '.join(sorted(missing))}")
            b["parts"] = [x for x in b["parts"] if x.get("id") not in ids]
            return f"убраны: {', '.join(a['parts'])}"
        return mutate(a, "board", fn)

    def fix_schematics(board_path: Path, fn) -> list[str]:
        """Применяет fn(схема, id экземпляра) ко всем схемам с этой макеткой и сохраняет их."""
        out = []
        for sp, sd, iids in store.schematics_using(board_path):
            n = sum(fn(sd, iid) for iid in iids)
            if n:
                store.write(sp, sd)
                out.append(f"{store.rel(sp)}: {n}")
        return out

    @srv.tool("bb_set_port", "Добавляет или меняет выход макетки (именованное отверстие для связей в схеме). "
              "new_name переименовывает выход и чинит связи во всех схемах папки.",
              obj({"path": P_BOARD_PATH, "name": {"type": "string"}, "hole": {"type": "string"},
                   "dir": {"type": "string", "enum": PORT_DIR_ENUM},
                   "control": {"type": "boolean", "description": "управляющий: остаётся у свёрнутого блока"},
                   "color": {"type": "string"}, "style": {"type": "string", "enum": ["tag", "dot"]},
                   "label_side": {"type": "string", "enum": ["left", "right", ""]},
                   "note": {"type": "string"}, "new_name": {"type": "string"}, "force": P_FORCE},
                  ["path", "name"]))
    def _port(a):
        renamed = {}

        def fn(b, p):
            name = check_id(a["name"], "имя выхода")
            port = M.find_port(b, name)
            if port is None:
                port = {"name": name, "hole": hole(need(a, "hole"))}
                b["ports"].append(port)
                verb = "добавлен"
            else:
                verb = "изменён"
                if a.get("hole"):
                    port["hole"] = hole(a["hole"])
            for k in ("dir", "control", "color", "style", "label_side", "note"):
                if a.get(k) is not None:
                    if a[k] == "" or a[k] is False:
                        port.pop(k, None)
                    else:
                        port[k] = a[k]
            msg = f"выход {name} @{port['hole']} {verb}"
            if a.get("new_name"):
                new = check_id(a["new_name"], "имя выхода")
                if M.find_port(b, new):
                    raise ToolError(f"выход «{new}» уже есть")
                port["name"] = new
                if rename_variant_keys(b, "ports", "name", name, new):
                    msg += " (и в вариантах)"
                renamed.update(old=name, new=new, path=p)
                msg += f", переименован в {new}"
            return msg
        res = mutate(a, "board", fn)
        if renamed:
            fixed = fix_schematics(renamed["path"], lambda s, iid: rename_endpoints(
                s, f"{iid}.{renamed['old']}", f"{iid}.{renamed['new']}", whole_instance=False))
            res["schematics_fixed"] = fixed or "связей с этим выходом нет"
        return res

    @srv.tool("bb_remove_port", "Удаляет выход макетки и связи с ним во всех схемах папки.",
              obj({"path": P_BOARD_PATH, "name": {"type": "string"}, "force": P_FORCE}, ["path", "name"]))
    def _rm_port(a):
        hold = {}

        def fn(b, p):
            if not M.find_port(b, a["name"]):
                raise ToolError(f"нет выхода «{a['name']}»; есть: {', '.join(M.port_names(b))}")
            b["ports"] = [x for x in b["ports"] if x.get("name") != a["name"]]
            hold["p"] = p
            return f"удалён выход {a['name']}"
        res = mutate(a, "board", fn)
        fixed = fix_schematics(hold["p"], lambda s, iid: drop_endpoints(s, lambda ep: ep == f"{iid}.{a['name']}"))
        res["schematics_fixed"] = fixed or "связей с этим выходом не было"
        return res

    # ---------------------------------------------------------------- схема
    @srv.tool("bb_create_schematic", "Создаёт файл схемы (*.schematic.json).",
              obj({"path": P_SCHEM_PATH, "name": {"type": "string"},
                   "overwrite": {"type": "boolean", "default": False}}, ["path"]))
    def _create_schem(a):
        p = store.resolve(need(a, "path"), SCHEM_SUFFIX)
        if p.exists() and not a.get("overwrite"):
            raise ToolError(f"{store.rel(p)} уже есть (overwrite=true, чтобы заменить)")
        s = M.new_schematic(a.get("name") or p.name.split(".")[0])
        return mutate(a, "schematic", lambda d, _p: f"схема «{d['name']}»", create=s)

    @srv.tool("bb_set_schematic", "Название схемы и земля (ground: выходы вида «ESP.GND», чья цепь станет 0; "
              "пустой список = все выходы с dir gnd).",
              obj({"path": P_SCHEM_PATH, "name": {"type": "string"},
                   "ground": {"type": "array", "items": {"type": "string"}}, "force": P_FORCE}, ["path"]))
    def _set_schem(a):
        def fn(s, _p):
            done = []
            if a.get("name") is not None:
                s["name"] = a["name"]
                done.append(f"name={a['name']}")
            if a.get("ground") is not None:
                s["ground"] = list(a["ground"])
                done.append(f"ground={a['ground']}")
            return ", ".join(done) or "ничего не менялось"
        return mutate(a, "schematic", fn)

    def board_ref(schem_path: Path, board: str) -> str:
        bp = store.existing(board)
        if store.is_example(bp):
            raise ToolError(f"{store.rel(bp)} — пример; сначала bb_copy_example(path=\"{store.rel(bp)}\", "
                            "to_dir=<папка схемы>) и ставьте скопированную макетку")
        kind, _ = store.read(bp)
        if kind != "board":
            raise ToolError(f"{store.rel(bp)} — не файл макетки")
        return os.path.relpath(bp, schem_path.parent)

    @srv.tool("bb_add_instance", "Ставит в схему экземпляр макетки из файла. Одну макетку можно поставить "
              "несколько раз под разными id. Без position — справа от остальных.",
              obj({"path": P_SCHEM_PATH, "id": {"type": "string", "description": "id экземпляра (P1, ESP…)"},
                   "board": {"type": "string", "description": "файл макетки относительно папки проектов"},
                   "position": P_XY, "rotation": {"type": "integer", "enum": [0, 90, 180, 270],
                                                  "description": "по умолчанию — orientation макетки"},
                   "view": {"type": "string", "enum": ["full", "block", "simple"], "default": "full",
                            "description": "full — целиком, block — блок с управляющими и подключёнными выходами, "
                                           "simple — блок только с управляющими"},
                   "variant": {"type": "string", "description": "id варианта макетки (bb_get покажет variants)"},
                   "force": P_FORCE}, ["path", "id", "board"]))
    def _add_inst(a):
        def fn(s, p):
            iid = check_id(a["id"], "id экземпляра")
            if M.find_instance(s, iid):
                raise ToolError(f"экземпляр «{iid}» уже есть")
            ref = board_ref(p, a["board"])
            inst = {"id": iid, "board": ref, "rotation": 0, "view": a.get("view") or "full"}
            if a.get("variant"):
                inst["variant"] = a["variant"]
            boards, _ = M.resolve_boards({"instances": s["instances"] + [inst]}, p.parent)
            # как в редакторе: без rotation экземпляр повёрнут так же, как макетка (её orientation)
            inst["rotation"] = int(a["rotation"]) if a.get("rotation") is not None else \
                int((boards.get(ref) or {}).get("orientation", 0) or 0)
            inst["position"] = list(a["position"]) if a.get("position") else free_position(s, boards)
            s["instances"].append(inst)
            b = boards.get(ref) or {}
            return f"{iid} ← {ref} @ {inst['position']}; выходы: {', '.join(M.port_names(b)) or 'нет'}"
        return mutate(a, "schematic", fn)

    @srv.tool("bb_update_instance", "Меняет экземпляр в схеме: set (position, rotation, view, board, variant; null "
              "удаляет поле, variant=null — базовая макетка), new_id "
              "переименовывает и чинит связи.",
              obj({"path": P_SCHEM_PATH, "instance": P_INST, "set": {"type": "object"},
                   "new_id": {"type": "string"}, "force": P_FORCE}, ["path", "instance"]))
    def _upd_inst(a):
        def fn(s, p):
            inst = M.find_instance(s, need(a, "instance"))
            if inst is None:
                raise ToolError(f"нет экземпляра «{a['instance']}»")
            ch = dict(a.get("set") or {})
            if ch.get("board"):
                ch["board"] = board_ref(p, ch["board"])
            done = apply_set(inst, ch)
            if a.get("new_id"):
                new = check_id(a["new_id"], "id экземпляра")
                if M.find_instance(s, new):
                    raise ToolError(f"«{new}» уже есть")
                n = rename_endpoints(s, inst["id"], new, whole_instance=True)
                done.append(f"id {inst['id']}→{new} (связей исправлено: {n})")
                inst["id"] = new
            return ", ".join(done) or "ничего не менялось"
        return mutate(a, "schematic", fn)

    @srv.tool("bb_remove_instance", "Убирает экземпляр из схемы вместе с его связями (файл макетки остаётся).",
              obj({"path": P_SCHEM_PATH, "instance": P_INST, "force": P_FORCE}, ["path", "instance"]))
    def _rm_inst(a):
        def fn(s, _p):
            inst = M.find_instance(s, need(a, "instance"))
            if inst is None:
                raise ToolError(f"нет экземпляра «{a['instance']}»")
            s["instances"].remove(inst)
            n = drop_endpoints(s, lambda ep: isinstance(ep, str) and ep.startswith(inst["id"] + "."))
            return f"убран {inst['id']}, связей удалено: {n}"
        return mutate(a, "schematic", fn)

    @srv.tool("bb_connect", "Связывает выходы экземпляров схемы. Одиночная связь: from + to («P1.OUT» ↔ "
              "«ESP.IO34»). Множественная (общая шина: земля, питание): name + ends — если связь с таким "
              "name уже есть, концы в неё добавляются. Один выход может быть в нескольких связях.",
              obj({"path": P_SCHEM_PATH, "from": {"type": "string"}, "to": {"type": "string"},
                   "name": {"type": "string", "description": "имя множественной связи (GND, 3V3…)"},
                   "ends": {"type": "array", "items": {"type": "string"}, "description": "концы множественной связи"},
                   "label": {"type": "string"}, "color": {"type": "string"}, "force": P_FORCE},
                  ["path"]))
    def _connect(a):
        def fn(s, p):
            boards, _ = M.resolve_boards(s, p.parent)
            eps = set(M.all_endpoints(s, boards))
            multi = bool(a.get("ends") or a.get("name"))
            new_ends = list(a.get("ends") or []) if multi else [need(a, "from"), need(a, "to")]
            if multi and (a.get("from") or a.get("to")):
                new_ends += [e for e in (a.get("from"), a.get("to")) if e]
            if not new_ends:
                raise ToolError("нужны from + to (одиночная связь) или name + ends (множественная)")
            for ep in new_ends:
                if ep not in eps and not a.get("force"):
                    iid = ep.split(".", 1)[0]
                    near = [e for e in sorted(eps) if e.startswith(iid + ".")]
                    raise ToolError(f"нет выхода «{ep}». У {iid}: {', '.join(near) or 'нет такого экземпляра'}")
            if multi:
                name = a.get("name") or ""
                l = next((x for x in s["links"] if name and isinstance(x.get("ends"), list)
                          and x.get("name") == name), None)
                if l is None:
                    if len(set(new_ends)) < 2:
                        raise ToolError("у новой множественной связи должно быть хотя бы 2 конца")
                    l = {"name": name, "ends": []} if name else {"ends": []}
                    s["links"].append(l)
                    verb = "новая связь"
                else:
                    verb = "дополнена"
                l["ends"] += [e for e in dict.fromkeys(new_ends) if e not in l["ends"]]
            else:
                for x in s["links"]:
                    if not isinstance(x.get("ends"), list) and set(link_ends(x)) == set(new_ends):
                        raise ToolError("такая связь уже есть")
                l = {"from": new_ends[0], "to": new_ends[1]}
                s["links"].append(l)
                verb = "связь"
            for k in ("label", "color"):
                if a.get(k):
                    l[k] = a[k]
            return f"{verb}: {link_text(l)}"
        return mutate(a, "schematic", fn)

    @srv.tool("bb_disconnect", "Удаляет связь. Одиночная: from + to (порядок неважен). Множественная: name — "
              "удалить целиком; name + ends — убрать из неё эти концы.",
              obj({"path": P_SCHEM_PATH, "from": {"type": "string"}, "to": {"type": "string"},
                   "name": {"type": "string"}, "ends": {"type": "array", "items": {"type": "string"}}},
                  ["path"]))
    def _disconnect(a):
        def fn(s, _p):
            if a.get("name"):
                l = next((x for x in s["links"] if isinstance(x.get("ends"), list) and x.get("name") == a["name"]), None)
                if l is None:
                    names = [x.get("name") for x in s["links"] if isinstance(x.get("ends"), list)]
                    raise ToolError(f"нет множественной связи «{a['name']}»; есть: {', '.join(map(str, names)) or '—'}")
                if not a.get("ends"):
                    s["links"].remove(l)
                    return f"удалена связь {link_text(l)}"
                gone = set(a["ends"])
                l["ends"] = [e for e in l["ends"] if e not in gone]
                if len(l["ends"]) < 2:
                    s["links"].remove(l)
                    return f"из «{a['name']}» убраны {', '.join(gone)}; осталось меньше двух концов — связь удалена"
                return f"из «{a['name']}» убраны {', '.join(gone)}"
            pair = {need(a, "from"), need(a, "to")}
            n = len(s["links"])
            s["links"] = [l for l in s["links"] if isinstance(l.get("ends"), list) or set(link_ends(l)) != pair]
            if n == len(s["links"]):
                raise ToolError("такой одиночной связи нет (для общей шины укажите name)")
            return f"удалена связь {a['from']} ↔ {a['to']}"
        return mutate(a, "schematic", fn)

    @srv.tool("bb_copy_instance", "Копирует экземпляр в схеме: копия получает ту же макетку и вариант и "
              "добавляется во все множественные связи оригинала (одиночные не копируются).",
              obj({"path": P_SCHEM_PATH, "instance": P_INST,
                   "new_id": {"type": "string", "description": "id копии; без него — следующий номер (P3…)"},
                   "position": P_XY, "force": P_FORCE}, ["path", "instance"]))
    def _copy_inst(a):
        def fn(s, p):
            try:
                new = M.copy_instance(s, need(a, "instance"),
                                      check_id(a["new_id"], "id экземпляра") if a.get("new_id") else None)
            except M.ProjectError as e:
                raise ToolError(str(e)) from e
            inst = M.find_instance(s, new)
            if a.get("position"):
                inst["position"] = list(a["position"])
            else:
                rest = {**s, "instances": [i for i in s["instances"] if i["id"] != new]}
                boards, _ = M.resolve_boards(s, p.parent)
                inst["position"] = free_position(rest, boards)
            return f"{a['instance']} → {new} @ {inst['position']}"
        return mutate(a, "schematic", fn)

    # ---------------------------------------------------------------- варианты макетки
    @srv.tool("bb_set_variant", "Создаёт или дополняет вариант макетки — её слегка изменённую копию в том же "
              "файле (другой номинал, нет детали…). parts: {id: полная деталь | null}, ports: {имя: выход | "
              "null}; null удаляет деталь/выход в варианте. Патч сливается с уже записанным; "
              "replace=true заменяет его целиком. Экземпляр выбирает вариант полем variant.",
              obj({"path": P_BOARD_PATH, "id": {"type": "string", "description": "id варианта"},
                   "title": {"type": "string"},
                   "parts": {"type": "object", "description": "{\"R14\": {\"kind\": \"resistor\", \"pins\": [\"b10\",\"b14\"], \"value\": \"4,7к\"}, \"C5\": null}"},
                   "ports": {"type": "object"}, "replace": {"type": "boolean", "default": False},
                   "force": P_FORCE}, ["path", "id"]))
    def _set_variant(a):
        def fn(b, _p):
            vid = check_id(a["id"], "id варианта")
            variants = b.setdefault("variants", [])
            v = M.find_variant(b, vid)
            if v is None:
                v = {"id": vid, "title": a.get("title") or vid, "parts": {}, "ports": {}}
                variants.append(v)
                verb = "создан"
            else:
                verb = "изменён"
                if a.get("replace"):
                    v["parts"], v["ports"] = {}, {}
            if a.get("title"):
                v["title"] = a["title"]
            base_parts = {x.get("id"): x for x in b.get("parts", [])}
            for pid, spec in (a.get("parts") or {}).items():
                if spec is None:
                    if pid not in base_parts:
                        raise ToolError(f"в базовой макетке нет детали «{pid}» — удалять нечего")
                    v.setdefault("parts", {})[pid] = None
                    continue
                spec = dict(spec)
                spec.setdefault("id", pid)
                if spec["id"] != pid:
                    raise ToolError(f"ключ «{pid}» и id детали «{spec['id']}» не совпадают")
                if "kind" not in spec and pid in base_parts:
                    spec = {**base_parts[pid], **spec}
                v.setdefault("parts", {})[pid] = build_part({"parts": []}, spec)
            base_ports = {x.get("name"): x for x in b.get("ports", [])}
            for name, spec in (a.get("ports") or {}).items():
                if spec is None:
                    v.setdefault("ports", {})[name] = None
                    continue
                spec = {**base_ports.get(name, {}), **spec, "name": name}
                spec["hole"] = hole(need(spec, "hole"))
                v.setdefault("ports", {})[name] = spec
            eff = effective_board(b, vid)
            return f"вариант {vid} {verb}: деталей {len(eff['parts'])}, выходов {len(eff['ports'])}"
        res = mutate(a, "board", fn)
        p, _k, data = store.load(a["path"], "board")
        vrep = M.validate_board(effective_board(data, a["id"]), where=f"{data.get('id')}#{a['id']}")
        res["variant_report"] = vrep.as_dict()
        return res

    @srv.tool("bb_remove_variant", "Удаляет вариант из файла макетки. Экземпляры с этим вариантом во всех "
              "схемах папки переводятся на базовую макетку.",
              obj({"path": P_BOARD_PATH, "id": {"type": "string"}, "force": P_FORCE}, ["path", "id"]))
    def _rm_variant(a):
        hold = {}

        def fn(b, p):
            v = M.find_variant(b, a["id"])
            if v is None:
                raise ToolError(f"нет варианта «{a['id']}»; есть: {', '.join(x.get('id') for x in b.get('variants', [])) or '—'}")
            b["variants"].remove(v)
            hold["p"] = p
            return f"удалён вариант {a['id']}"
        res = mutate(a, "board", fn)

        def unset(s, iid):
            inst = M.find_instance(s, iid)
            if inst.get("variant") == a["id"]:
                del inst["variant"]
                return 1
            return 0
        res["schematics_fixed"] = fix_schematics(hold["p"], unset) or "экземпляров с этим вариантом не было"
        return res

    @srv.tool("bb_detach_variant", "Выделяет вариант в отдельный файл макетки; из исходного файла вариант "
              "удаляется. Экземпляры с этим вариантом во всех схемах переводятся на новый файл.",
              obj({"path": P_BOARD_PATH, "id": {"type": "string", "description": "id варианта"},
                   "new_path": {"type": "string", "description": "новый файл, например boards/pbit1_soft.board.json"},
                   "new_id": {"type": "string", "description": "id новой макетки; по умолчанию имя файла"},
                   "force": P_FORCE}, ["path", "id", "new_path"]))
    def _detach(a):
        np_ = store.resolve(a["new_path"], BOARD_SUFFIX)
        if np_.exists():
            raise ToolError(f"{store.rel(np_)} уже есть")
        hold = {}

        def fn(b, p):
            if M.find_variant(b, a["id"]) is None:
                raise ToolError(f"нет варианта «{a['id']}»")
            nid = check_id(a.get("new_id") or np_.name.split(".")[0], "id макетки")
            try:
                hold["new"] = M.detach_variant(b, a["id"], nid)
            except M.ProjectError as e:
                raise ToolError(str(e)) from e
            b["variants"] = [v for v in b["variants"] if v.get("id") != a["id"]]
            hold["p"] = p
            return f"вариант {a['id']} → {store.rel(np_)}"
        res = mutate(a, "board", fn)
        store.write(np_, M.normalize_board(hold["new"]))

        fixed = []
        for sp, sd, iids in store.schematics_using(hold["p"]):
            n = 0
            for iid in iids:
                inst = M.find_instance(sd, iid)
                if inst.get("variant") == a["id"]:
                    inst.pop("variant")
                    inst["board"] = os.path.relpath(np_, sp.parent)
                    n += 1
            if n:
                store.write(sp, sd)
                fixed.append(f"{store.rel(sp)}: {n}")
        res["new_board"] = store.rel(np_)
        res["schematics_fixed"] = fixed or "экземпляров с этим вариантом не было"
        return res

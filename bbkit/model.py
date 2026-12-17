"""Модель: макетки (по файлу на макетку) и схемы из экземпляров макеток.

Формат описан в tools/breadboard/FORMAT.md. Коротко:

  *.board.json      одна макетка: размер, детали в отверстиях, именованные выходы
  *.schematic.json  схема: экземпляры макеток (ссылки на файлы) + связи между их выходами

Отверстия: a1…j30 (столбец + ряд) и шины L+5, L-5, R+5, R-5.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

BOARD_FORMAT = "pbit-board/2"
SCHEMATIC_FORMAT = "pbit-schematic/2"

MAIN_COLS = "abcdefghij"
RAILS = ("L+", "L-", "R+", "R-")
ROTATIONS = (0, 90, 180, 270)

# ---------------------------------------------------------------- библиотека

# pins: число ножек; None — задаётся через pin1 (+ size / preset)
PART_KINDS = {
    "wire":       {"title": "Провод",          "pins": 2, "layer": "base",       "prefix": "J"},
    "resistor":   {"title": "Резистор",        "pins": 2, "layer": "resistors",  "prefix": "R"},
    "capacitor":  {"title": "Конденсатор",     "pins": 2, "layer": "capacitors", "prefix": "C"},
    "diode":      {"title": "Диод",            "pins": 2, "layer": "base",       "prefix": "D"},
    "led":        {"title": "Светодиод",       "pins": 2, "layer": "base",       "prefix": "LED"},
    "pot":        {"title": "Потенциометр",    "pins": 3, "layer": "resistors",  "prefix": "RV"},
    "transistor": {"title": "Транзистор",      "pins": 3, "layer": "base",       "prefix": "Q"},
    "dip":        {"title": "Микросхема DIP",  "pins": None, "layer": "base",    "prefix": "U"},
    "source":     {"title": "Источник питания", "pins": 2, "layer": "base",      "prefix": "BAT"},
    "esp32":      {"title": "ESP32",           "pins": None, "layer": "base",    "prefix": "ESP"},
    "tag":        {"title": "Метка",           "pins": 1, "layer": "base",       "prefix": "T"},
}

DEFAULT_PIN_NAMES = {
    "transistor": ["C", "B", "E"],
    "pot": ["1", "W", "2"],
    "diode": ["A", "K"],
    "led": ["A", "K"],
    "source": ["+", "-"],
}

# Платы-модули, которые ставятся на макетку как деталь (kind "esp32").
# left — выводы, идущие вниз от pin1; right — выводы в столбце right_col с того же ряда.
MODULE_PRESETS = {
    "esp32_devkit_30": {
        "title": "ESP32 DevKit V1 (30 pin)",
        "short": "ESP32 30p",
        "left": ["EN", "IO36", "IO39", "IO34", "IO35", "IO32", "IO33", "IO25",
                 "IO26", "IO27", "IO14", "IO12", "IO13", "GND", "VIN"],
        "right": ["IO23", "IO22", "TX", "RX", "IO21", "IO19", "IO18", "IO5",
                  "IO17", "IO16", "IO4", "IO2", "IO15", "GND2", "3V3"],
        "bus": [["GND", "GND2"]],
        "color": "#1d3557",
    },
    # та же DevKit V1 на 30 выводов, но шире: ряды выводов на 3 отверстия дальше друг от друга
    # (вывод 1 в b -> правый ряд в j). Подписи — как на шелкографии платы (D13, VN, VP, RX2 …);
    # имена выводов для схемы и симуляции остаются IO13, IO39 … — те же, что у узкой.
    "esp32_devkit_30w": {
        "title": "ESP32 DevKit V1 (30 pin), широкая",
        "short": "ESP32 30p W",
        "left": ["EN", "IO36", "IO39", "IO34", "IO35", "IO32", "IO33", "IO25",
                 "IO26", "IO27", "IO14", "IO12", "IO13", "GND", "VIN"],
        "right": ["IO23", "IO22", "TX", "RX", "IO21", "IO19", "IO18", "IO5",
                  "IO17", "IO16", "IO4", "IO2", "IO15", "GND2", "3V3"],
        "bus": [["GND", "GND2"]],
        "span": 8,
        "labels": {"IO36": "VP", "IO39": "VN", "IO34": "D34", "IO35": "D35", "IO32": "D32", "IO33": "D33",
                   "IO25": "D25", "IO26": "D26", "IO27": "D27", "IO14": "D14", "IO12": "D12", "IO13": "D13",
                   "IO23": "D23", "IO22": "D22", "TX": "TX0", "RX": "RX0", "IO21": "D21", "IO19": "D19",
                   "IO18": "D18", "IO5": "D5", "IO17": "TX2", "IO16": "RX2", "IO4": "D4", "IO2": "D2",
                   "IO15": "D15", "GND2": "GND"},
        "color": "#1d3557",
    },
    "esp32_devkit_38": {
        "title": "ESP32 DevKitC (38 pin)",
        "short": "ESP32 38p",
        "left": ["3V3", "EN", "IO36", "IO39", "IO34", "IO35", "IO32", "IO33",
                 "IO25", "IO26", "IO27", "IO14", "IO12", "GND", "IO13", "SD2",
                 "SD3", "CMD", "5V"],
        "right": ["GND3", "IO23", "IO22", "TX", "RX", "IO21", "GND2", "IO19",
                  "IO18", "IO5", "IO17", "IO16", "IO4", "IO0", "IO2", "IO15",
                  "SD1", "SD0", "CLK"],
        "bus": [["GND", "GND2", "GND3"]],
        "color": "#1d3557",
    },
}

# Цвет выхода по умолчанию — по направлению
# вид макетки-блока на схеме: board["block"] = {"shape", "width", "fill", "label", "sides": {выход: сторона}, "order": [...]}
BLOCK_SHAPES = {"rect": "прямоугольник", "chip": "микросхема (выемка сверху)", "round": "скруглённый", "module": "модуль (полоса сверху)"}
BLOCK_SIDES = ("auto", "left", "right", "top", "bottom")
# слои сборки: одинаковые детали вместе, в порядке, в каком их удобно ставить (метки видны всегда)
ASSEMBLY_LAYERS = [
    ("wires", "Провода", ("wire",)),
    ("resistors", "Резисторы", ("resistor", "pot")),
    ("diodes", "Диоды и светодиоды", ("diode", "led")),
    ("capacitors", "Конденсаторы", ("capacitor",)),
    ("transistors", "Транзисторы", ("transistor",)),
    ("chips", "Микросхемы", ("dip",)),
    ("modules", "Модули", ("esp32",)),
    ("power", "Питание", ("source",)),
]


def assembly_layers(board: dict) -> list[dict]:
    """Слои сборки, которые есть на макетке: [{key, title, kinds, parts: [id]}] по порядку."""
    out = []
    for key, title, kinds in ASSEMBLY_LAYERS:
        ids = [p.get("id", "") for p in board.get("parts", []) if p.get("kind") in kinds]
        if ids:
            out.append({"key": key, "title": title, "kinds": list(kinds), "parts": ids})
    return out


ORIENTATIONS = (0, 90, 180, 270)  # board["orientation"]: как макетка повёрнута в редакторе и у новых экземпляров
INSTANCE_VIEWS = ("full", "block", "simple")  # полная, свёрнутая, упрощённая (только управляющие)
PORT_DIRS = {
    "in":    {"title": "вход",    "color": "#2a9d8f"},
    "out":   {"title": "выход",   "color": "#e76f51"},
    "io":    {"title": "вход/выход", "color": "#7d3c98"},
    "power": {"title": "питание", "color": "#c0392b"},
    "gnd":   {"title": "земля",   "color": "#264653"},
    "":      {"title": "—",       "color": "#6c3483"},
}

ID_RE = re.compile(r"^[^.\s:/]+$")
HOLE_RE = re.compile(r"^\s*([a-jA-J]|[LRlr]\s*[+\-−–])\s*(\d+)\s*$")


class ProjectError(ValueError):
    pass


# ---------------------------------------------------------------- отверстия

def norm_hole(text: str) -> str:
    """'L−5' / 'l-5' / ' a 7' -> 'L-5' / 'a7'."""
    if not isinstance(text, str):
        raise ProjectError(f"отверстие должно быть строкой: {text!r}")
    m = HOLE_RE.match(text)
    if not m:
        raise ProjectError(f"не понимаю отверстие «{text}» (пример: a5, L+3, R-10)")
    col = m.group(1).replace(" ", "").replace("−", "-").replace("–", "-")
    col = col.upper() if len(col) == 2 else col.lower()
    return f"{col}{int(m.group(2))}"


def split_hole(hole: str) -> tuple[str, int]:
    hole = norm_hole(hole)
    if hole[0] in "LR":
        return hole[:2], int(hole[2:])
    return hole[0], int(hole[1:])


def pretty_hole(hole: str) -> str:
    return str(hole).replace("-", "−")


def mirror_col(col: str) -> str:
    return MAIN_COLS[9 - MAIN_COLS.index(col)]


def hole_exists(board: dict, hole: str) -> bool:
    try:
        col, row = split_hole(hole)
    except ProjectError:
        return False
    if not 1 <= row <= int(board.get("rows", 30)):
        return False
    if col in RAILS:
        return bool(board.get("rails", True))
    return col in MAIN_COLS


def strip_of(hole: str, board: dict | None = None) -> str:
    """Электрический узел отверстия внутри макетки: полуряд ('12L'/'12R') или шина."""
    col, row = split_hole(hole)
    if col in RAILS:
        if board is not None and board.get("split_rails"):
            return f"{col}/{1 if row <= int(board.get('rows', 30)) // 2 else 2}"
        return col
    return f"{row}{'L' if col in 'abcde' else 'R'}"


def iter_holes(board: dict):
    for r in range(1, int(board.get("rows", 30)) + 1):
        for c in MAIN_COLS:
            yield f"{c}{r}"
        if board.get("rails", True):
            for c in RAILS:
                yield f"{c}{r}"


# ---------------------------------------------------------------- макетка

def new_board(board_id: str = "board", rows: int = 30, title: str = "") -> dict:
    return {"format": BOARD_FORMAT, "id": board_id, "title": title or board_id,
            "rows": rows, "rails": True, "parts": [], "ports": [], "notes": []}


def normalize_board(b: dict) -> dict:
    if not isinstance(b, dict):
        raise ProjectError("макетка должна быть объектом JSON")
    b = copy.deepcopy(b)
    b.pop("type", None)
    b.pop("position", None)
    b.pop("rotation", None)
    b["format"] = BOARD_FORMAT
    b.setdefault("id", "board")
    b.setdefault("title", b["id"])
    b.setdefault("rows", 30)
    b.setdefault("rails", True)
    b.setdefault("parts", [])
    b.setdefault("ports", [])
    b.setdefault("notes", [])
    b.pop("variant", None)
    for p in b["parts"]:
        _normalize_part(p)
    for v in b.get("variants", []):
        v.setdefault("parts", {})
        v.setdefault("ports", {})
        for p in v["parts"].values():
            if isinstance(p, dict):
                _normalize_part(p)
    for port in b["ports"]:
        try:
            port["hole"] = norm_hole(port.get("hole", ""))
        except ProjectError:
            pass
    return b


def _normalize_part(p: dict) -> None:
    try:
        if "pin1" in p:
            p["pin1"] = norm_hole(p["pin1"])
        if "at" in p:
            p["at"] = norm_hole(p["at"])
        pins = p.get("pins")
        if isinstance(pins, dict):
            p["pins"] = {k: norm_hole(v) for k, v in pins.items()}
        elif isinstance(pins, list):
            p["pins"] = [norm_hole(v) for v in pins]
        if p.get("kind") == "esp32":
            p.setdefault("preset", "esp32_devkit_30")
    except ProjectError:
        pass


def module_def(part: dict) -> dict:
    d = dict(MODULE_PRESETS.get(part.get("preset", "esp32_devkit_30"), MODULE_PRESETS["esp32_devkit_30"]))
    for k in ("left", "right", "bus", "color", "span", "labels"):
        if k in part:
            d[k] = part[k]
    return d


def part_legs(part: dict) -> list[tuple[str, str]]:
    """[(имя ножки, отверстие)]. Бросает ProjectError."""
    kind = part.get("kind")
    pid = part.get("id", "?")
    if kind not in PART_KINDS:
        raise ProjectError(f"{pid}: неизвестный вид детали «{kind}»")
    if kind == "tag":
        return []
    if kind == "dip":
        n = int(part.get("size", 8))
        if n < 2 or n % 2:
            raise ProjectError(f"{pid}: у DIP должно быть чётное число ножек")
        if "pin1" not in part:
            raise ProjectError(f"{pid}: не задана ножка 1 (pin1)")
        col, row = split_hole(part["pin1"])
        if col not in MAIN_COLS:
            raise ProjectError(f"{pid}: ножка 1 DIP должна быть в поле a–j")
        other, half = mirror_col(col), n // 2
        # ножка 1 в a–e: выемка вверху, ножки идут вниз; в f–j: корпус повёрнут на 180°
        step = 1 if col in "abcde" else -1
        legs = [(str(i + 1), f"{col}{row + step * i}") for i in range(half)]
        legs += [(str(half + i + 1), f"{other}{row + step * (half - 1 - i)}") for i in range(half)]
        return legs
    if kind == "esp32":
        if "pin1" not in part:
            raise ProjectError(f"{pid}: не задано отверстие первого вывода (pin1)")
        col, row = split_hole(part["pin1"])
        if col not in MAIN_COLS:
            raise ProjectError(f"{pid}: pin1 должен быть в поле a–j")
        d = module_def(part)
        rcol = part.get("right_col")
        if not rcol and d.get("span"):
            # ширина платы задана в пресете: правый ряд — через span столбцов от вывода 1
            k = MAIN_COLS.index(col) + (d["span"] if col in "abcde" else -d["span"])
            if not 0 <= k < len(MAIN_COLS):
                lo = MAIN_COLS[: len(MAIN_COLS) - d["span"]]
                raise ProjectError(f"{pid}: плата шириной {d['span']} столбцов не помещается — "
                                   f"вывод 1 ставьте в {lo[0]}–{lo[-1]} (или задайте right_col)")
            rcol = MAIN_COLS[k]
        rcol = rcol or mirror_col(col)
        if rcol not in MAIN_COLS:
            raise ProjectError(f"{pid}: right_col должен быть буквой a–j")
        legs = [(n, f"{col}{row + i}") for i, n in enumerate(d["left"])]
        legs += [(n, f"{rcol}{row + i}") for i, n in enumerate(d["right"])]
        return legs
    pins = part.get("pins")
    need = PART_KINDS[kind]["pins"]
    if isinstance(pins, dict):
        legs = [(k, norm_hole(v)) for k, v in pins.items()]
    elif isinstance(pins, list):
        names = part.get("pin_names") or DEFAULT_PIN_NAMES.get(kind) or [str(i + 1) for i in range(len(pins))]
        legs = [(names[i] if i < len(names) else str(i + 1), norm_hole(h)) for i, h in enumerate(pins)]
    else:
        raise ProjectError(f"{pid}: не заданы ножки (pins)")
    if need and len(legs) != need:
        raise ProjectError(f"{pid}: нужно ножек {need}, задано {len(legs)}")
    return legs


def port_color(port: dict) -> str:
    return port.get("color") or PORT_DIRS.get(port.get("dir", ""), PORT_DIRS[""])["color"]


def port_names(board: dict) -> list[str]:
    return [p.get("name", "") for p in board.get("ports", [])]


def find_port(board: dict, name: str) -> dict | None:
    for p in board.get("ports", []):
        if p.get("name") == name:
            return p
    return None


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings}


def validate_board(b: dict, rep: Report | None = None, where: str = "") -> Report:
    rep = rep or Report()
    w = where or b.get("id", "?")
    rows = b.get("rows", 30)
    if not isinstance(rows, int) or not 2 <= rows <= 200:
        rep.errors.append(f"{w}: число рядов должно быть 2…200")
        return rep
    occupied: dict[str, list[str]] = {}
    pids = set()
    for p in b.get("parts", []):
        pid = p.get("id", "?")
        if not ID_RE.match(str(pid)):
            rep.errors.append(f"{w}: плохой id детали {pid!r}")
        if pid in pids:
            rep.errors.append(f"{w}: повторяется id детали «{pid}»")
        pids.add(pid)
        if p.get("kind") == "tag":
            if not hole_exists(b, p.get("at", "")):
                rep.errors.append(f"{w}/{pid}: метка вне макетки ({p.get('at')})")
            continue
        try:
            legs = part_legs(p)
        except ProjectError as e:
            rep.errors.append(f"{w}: {e}")
            continue
        for name, h in legs:
            if not hole_exists(b, h):
                rep.errors.append(f"{w}/{pid}: ножка {name} вне макетки ({pretty_hole(h)})")
            else:
                occupied.setdefault(h, []).append(pid)
        if len(legs) == 2 and hole_exists(b, legs[0][1]) and hole_exists(b, legs[1][1]) \
                and strip_of(legs[0][1], b) == strip_of(legs[1][1], b):
            rep.warnings.append(f"{w}/{pid}: обе ножки в одной полосе ({pretty_hole(legs[0][1])}, "
                                f"{pretty_hole(legs[1][1])}) — деталь закорочена")
    for h, who in sorted(occupied.items()):
        if len(who) > 1:
            rep.warnings.append(f"{w}: в отверстие {pretty_hole(h)} вставлено {len(who)} ножки ({', '.join(who)})")
    names = []
    for port in b.get("ports", []):
        n = port.get("name", "")
        if not n or not ID_RE.match(n):
            rep.errors.append(f"{w}: плохое имя выхода {n!r} (без точек, пробелов и /)")
        names.append(n)
        if not hole_exists(b, port.get("hole", "")):
            rep.errors.append(f"{w}: выход «{n}» вне макетки ({port.get('hole')})")
        if port.get("dir", "") not in PORT_DIRS:
            rep.errors.append(f"{w}: у выхода «{n}» неизвестное направление «{port.get('dir')}»")
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        rep.errors.append(f"{w}: повторяются имена выходов {dup}")
    if b.get("orientation", 0) not in ORIENTATIONS:
        rep.errors.append(f"{w}: ориентация макетки — {', '.join(map(str, ORIENTATIONS))} (градусы по часовой)")
    blk = b.get("block")
    if blk is not None:
        if not isinstance(blk, dict):
            rep.errors.append(f"{w}: block должен быть объектом")
        else:
            if blk.get("shape", "rect") not in BLOCK_SHAPES:
                rep.errors.append(f"{w}: неизвестная форма блока «{blk.get('shape')}» ({', '.join(BLOCK_SHAPES)})")
            for n, side in (blk.get("sides") or {}).items():
                if side not in BLOCK_SIDES:
                    rep.errors.append(f"{w}: сторона блока «{side}» у выхода «{n}» — нужно {', '.join(BLOCK_SIDES)}")
                if n not in names:
                    rep.warnings.append(f"{w}: в настройке блока упомянут несуществующий выход «{n}»")
            try:
                if blk.get("width") is not None and not (4 <= float(blk["width"]) <= 60):
                    rep.errors.append(f"{w}: ширина блока — от 4 до 60 шагов")
            except (TypeError, ValueError):
                rep.errors.append(f"{w}: ширина блока должна быть числом")
    return rep


# ---------------------------------------------------------------- схема

def new_schematic(name: str = "Новая схема") -> dict:
    return {"format": SCHEMATIC_FORMAT, "name": name, "instances": [], "links": [], "ground": []}


def normalize_schematic(s: dict) -> dict:
    if not isinstance(s, dict):
        raise ProjectError("схема должна быть объектом JSON")
    s = copy.deepcopy(s)
    s["format"] = SCHEMATIC_FORMAT
    s.setdefault("name", "")
    s.setdefault("instances", [])
    s.setdefault("links", [])
    s.setdefault("ground", [])
    for i in s["instances"]:
        i.setdefault("rotation", 0)
        i.setdefault("position", [0, 0])
        i.setdefault("view", "full")
        if isinstance(i.get("board"), dict):
            i["board"] = normalize_board(i["board"])
    return s


def file_kind(data: dict) -> str:
    """'board' | 'schematic' | 'unknown' по содержимому файла."""
    if not isinstance(data, dict):
        return "unknown"
    f = str(data.get("format", ""))
    if f.startswith("pbit-schematic") or "instances" in data:
        return "schematic"
    if f.startswith("pbit-board") or "parts" in data or "rows" in data:
        return "board"
    return "unknown"


def board_of(inst: dict, boards: dict) -> dict | None:
    """Макетка экземпляра (встроенная или из {ссылка: макетка}) с учётом его варианта."""
    ref = inst.get("board")
    base = ref if isinstance(ref, dict) else boards.get(ref)
    vid = inst.get("variant")
    if base is None or not vid:
        return base
    try:
        return apply_variant(base, vid)
    except ProjectError:
        return base


# ---------------------------------------------------------------- варианты макетки

def find_variant(board: dict, vid: str) -> dict | None:
    for v in board.get("variants", []):
        if v.get("id") == vid:
            return v
    return None


def apply_variant(board: dict, vid: str) -> dict:
    """Макетка с применённым вариантом. Вариант хранит только отличия от базовой:
    {"id", "title", "parts": {id: деталь | null}, "ports": {имя: выход | null}}
    — деталь/выход заменяется (или добавляется), null — удаляется."""
    v = find_variant(board, vid)
    if v is None:
        raise ProjectError(f"{board.get('id')}: нет варианта «{vid}»")
    out = copy.deepcopy({k: val for k, val in board.items() if k != "variants"})
    for key, idk in (("parts", "id"), ("ports", "name")):
        patch = v.get(key) or {}
        items = []
        seen = set()
        for it in out.get(key, []):
            k = it.get(idk)
            if k in patch:
                seen.add(k)
                if patch[k] is not None:
                    items.append(copy.deepcopy(patch[k]))
            else:
                items.append(it)
        for k, it in patch.items():
            if k not in seen and it is not None:
                items.append(copy.deepcopy(it))
        out[key] = items
    for p in out["parts"]:
        _normalize_part(p)
    out["variant"] = vid
    out["variant_title"] = v.get("title") or vid
    out["title"] = f"{board.get('title') or board.get('id')} · {v.get('title') or vid}"
    return out


def variant_diff(base: dict, eff: dict) -> dict:
    """Обратная операция: отличия eff от base в формате варианта (parts/ports)."""
    out = {}
    for key, idk in (("parts", "id"), ("ports", "name")):
        b = {it.get(idk): it for it in base.get(key, [])}
        e = {it.get(idk): it for it in eff.get(key, [])}
        d = {k: copy.deepcopy(v) for k, v in e.items() if b.get(k) != v}
        d.update({k: None for k in b if k not in e})
        out[key] = d
    return out


def detach_variant(board: dict, vid: str, new_id: str) -> dict:
    """Вариант -> самостоятельная макетка (для отдельного файла)."""
    v = find_variant(board, vid)
    eff = apply_variant(board, vid)
    eff.pop("variant", None)
    eff.pop("variant_title", None)
    eff["id"] = new_id
    eff["title"] = f"{board.get('title') or board.get('id')} · {(v or {}).get('title') or vid}"
    eff["format"] = BOARD_FORMAT
    return eff


# ---------------------------------------------------------------- связи

def link_ends(link: dict) -> list[str]:
    """Концы связи: одиночная {"from","to"} или множественная {"ends": [...], "name"}."""
    if isinstance(link.get("ends"), list):
        return [e for e in link["ends"] if e]
    return [e for e in (link.get("from"), link.get("to")) if e]


def is_multi(link: dict) -> bool:
    return isinstance(link.get("ends"), list)


def peer_labels(s: dict) -> dict[str, list[str]]:
    """Что писать рядом с выходом: адрес пары для одиночной связи,
    «имя (N)» или список остальных концов для множественной."""
    out: dict[str, list[str]] = {}
    for l in s.get("links", []):
        ends = link_ends(l)
        for e in ends:
            others = [x for x in ends if x != e]
            if is_multi(l) and l.get("name"):
                lab = f"{l['name']} ({len(ends)})"
            elif is_multi(l) and len(others) > 2:
                lab = f"{others[0]} +{len(others) - 1}"
            else:
                lab = ", ".join(others)
            if lab:
                out.setdefault(e, []).append(lab)
    return out


def copy_instance(s: dict, iid: str, new_id: str | None = None, offset=(0, 300)) -> str:
    """Копия экземпляра. Он добавляется во все множественные связи исходного,
    одиночные связи не копируются. Возвращает id копии."""
    src = find_instance(s, iid)
    if src is None:
        raise ProjectError(f"нет экземпляра «{iid}»")
    ids = {i["id"] for i in s["instances"]}
    if new_id is None:
        base = re.sub(r"\d+$", "", iid) or "P"
        n = 1
        while f"{base}{n}" in ids:
            n += 1
        new_id = f"{base}{n}"
    if new_id in ids:
        raise ProjectError(f"экземпляр «{new_id}» уже есть")
    dup = copy.deepcopy(src)
    dup["id"] = new_id
    pos = src.get("position") or [0, 0]
    dup["position"] = [pos[0] + offset[0], pos[1] + offset[1]]
    s["instances"].append(dup)
    for l in s.get("links", []):
        if is_multi(l):
            add = [new_id + e[len(iid):] for e in l["ends"] if e.startswith(iid + ".")]
            l["ends"] += [e for e in add if e not in l["ends"]]
    return new_id


def single_board_schematic(board: dict, inst_id: str | None = None) -> tuple[dict, dict]:
    """Схема из одной макетки — чтобы рисовать/считать отдельный файл макетки."""
    iid = inst_id or board.get("id", "B")
    return ({"format": SCHEMATIC_FORMAT, "name": board.get("title", iid),
             "instances": [{"id": iid, "board": "_self", "position": [0, 0], "rotation": 0, "view": "full"}],
             "links": [], "ground": []}, {"_self": board})


def split_endpoint(ep: str) -> tuple[str, str]:
    if not isinstance(ep, str) or "." not in ep:
        raise ProjectError(f"конец связи должен быть вида «Экземпляр.Выход»: {ep!r}")
    a, b = ep.split(".", 1)
    return a, b


def find_instance(s: dict, iid: str) -> dict | None:
    for i in s.get("instances", []):
        if i.get("id") == iid:
            return i
    return None


def all_endpoints(s: dict, boards: dict) -> list[str]:
    out = []
    for i in s.get("instances", []):
        b = board_of(i, boards)
        if b:
            out += [f"{i['id']}.{n}" for n in port_names(b)]
    return out


def validate_schematic(s: dict, boards: dict) -> Report:
    rep = Report()
    ids = set()
    seen_boards = set()
    for i in s.get("instances", []):
        iid = i.get("id")
        if not iid or not ID_RE.match(str(iid)):
            rep.errors.append(f"плохой id экземпляра {iid!r} (без точек, пробелов и /)")
            continue
        if iid in ids:
            rep.errors.append(f"повторяется id экземпляра «{iid}»")
        ids.add(iid)
        if i.get("rotation", 0) not in ROTATIONS:
            rep.errors.append(f"{iid}: поворот должен быть 0/90/180/270")
        if i.get("view", "full") not in INSTANCE_VIEWS:
            rep.errors.append(f"{iid}: view должен быть одним из: {', '.join(INSTANCE_VIEWS)}")
        b = board_of(i, boards)
        if b is None:
            rep.errors.append(f"{iid}: не найден файл макетки «{i.get('board')}»")
            continue
        if i.get("variant") and b.get("variant") != i.get("variant"):
            rep.errors.append(f"{iid}: у макетки нет варианта «{i.get('variant')}»")
        ref = i.get("board") if isinstance(i.get("board"), str) and i.get("board") != "_self" else b.get("id", iid)
        key = (str(ref), i.get("variant") or "")
        if key not in seen_boards:  # одну макетку (вариант) проверяем один раз
            seen_boards.add(key)
            validate_board(b, rep, where=str(ref) + (f" [{key[1]}]" if key[1] else ""))
    eps = set(all_endpoints(s, boards))
    for n, l in enumerate(s.get("links", [])):
        ends = link_ends(l) if is_multi(l) else [l.get("from"), l.get("to")]
        name = f"связь «{l['name']}»" if l.get("name") else f"связь №{n + 1}"
        for e in ends:
            if e not in eps:
                rep.errors.append(f"{name}: нет такого выхода «{e}»")
        if is_multi(l) and len(ends) < 2:
            rep.warnings.append(f"{name}: меньше двух концов")
    for g in s.get("ground", []):
        if g not in eps:
            rep.errors.append(f"ground: нет такого выхода «{g}»")
    return rep


def links_of(s: dict) -> dict[str, list[str]]:
    """{'P1.OUT': ['ESP.IO34', ...]} — с кем связан каждый выход."""
    peers: dict[str, list[str]] = {}
    for l in s.get("links", []):
        ends = link_ends(l)
        for e in ends:
            peers.setdefault(e, []).extend(x for x in ends if x != e)
    return peers


# ---------------------------------------------------------------- связность

class _DSU:
    def __init__(self):
        self.p: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def _safe(s: str) -> str:
    s = s.replace("+", "p").replace("-", "m").replace("−", "m")
    return re.sub(r"[^0-9A-Za-z_]", "_", s) or "n"


def netlist(s: dict, boards: dict) -> dict:
    """Цепи всей схемы. Узлы — 'Экз:полоса'. Провода, общие GND модуля и связи замыкают узлы.

    Возвращает {"nets": {имя: [узлы]}, "hole_net": {"P1:a5": имя},
                "parts": [{"inst","board","id","kind","value","model","params","pins":[(ножка, цепь)]}]}"""
    dsu = _DSU()
    parts_out = []
    for inst in s.get("instances", []):
        b = board_of(inst, boards)
        if b is None:
            continue
        iid = inst["id"]
        for p in b.get("parts", []):
            try:
                legs = part_legs(p)
            except ProjectError:
                continue
            nodes = [(n, f"{iid}:{strip_of(h, b)}") for n, h in legs if hole_exists(b, h)]
            for _, node in nodes:
                dsu.find(node)
            if p["kind"] == "wire":
                if len(nodes) == 2:
                    dsu.union(nodes[0][1], nodes[1][1])
                continue
            if p["kind"] == "esp32":
                byname = dict(nodes)
                for group in module_def(p).get("bus", []):
                    present = [byname[g] for g in group if g in byname]
                    for x in present[1:]:
                        dsu.union(present[0], x)
            if nodes:
                parts_out.append({"inst": iid, "board": inst.get("board") if isinstance(inst.get("board"), str) else iid,
                                  "id": p.get("id"), "kind": p["kind"], "value": p.get("value", ""),
                                  "model": p.get("model", ""), "preset": p.get("preset", ""),
                                  "sim": p.get("sim", {}), "pins": nodes})
        for port in b.get("ports", []):
            if hole_exists(b, port.get("hole", "")):
                dsu.find(f"{iid}:{strip_of(port['hole'], b)}")

    def ep_node(ep):
        try:
            iid, name = split_endpoint(ep)
        except ProjectError:
            return None
        inst = find_instance(s, iid)
        b = board_of(inst, boards) if inst else None
        port = find_port(b, name) if b else None
        if port and hole_exists(b, port.get("hole", "")):
            return f"{iid}:{strip_of(port['hole'], b)}"
        return None

    for l in s.get("links", []):
        nodes = [n for n in (ep_node(e) for e in link_ends(l)) if n]
        for n in nodes[1:]:
            dsu.union(nodes[0], n)

    labels: dict[str, list[str]] = {}
    for inst in s.get("instances", []):
        b = board_of(inst, boards)
        if b is None:
            continue
        for port in b.get("ports", []):
            node = ep_node(f"{inst['id']}.{port.get('name')}")
            if node:
                labels.setdefault(dsu.find(node), []).append(f"{inst['id']}_{port['name']}")
    ground = set()
    for g in s.get("ground", []):
        node = ep_node(g)
        if node:
            ground.add(dsu.find(node))
    if not s.get("ground"):  # авто: выход с направлением gnd
        for inst in s.get("instances", []):
            b = board_of(inst, boards)
            for port in (b or {}).get("ports", []):
                if port.get("dir") == "gnd":
                    node = ep_node(f"{inst['id']}.{port['name']}")
                    if node:
                        ground.add(dsu.find(node))

    names: dict[str, str] = {}
    used: set[str] = set()
    k = 0
    for r in sorted({dsu.find(x) for x in list(dsu.p)}):
        if r in ground:
            names[r] = "0"
            continue
        cand = next((_safe(x) for x in sorted(labels.get(r, [])) if _safe(x) not in used), None)
        if cand is None:
            k += 1
            cand = f"N{k:03d}"
        used.add(cand)
        names[r] = cand
    nets: dict[str, list[str]] = {}
    for x in dsu.p:
        nets.setdefault(names[dsu.find(x)], []).append(x)
    for v in nets.values():
        v.sort()
    hole_net = {}
    for inst in s.get("instances", []):
        b = board_of(inst, boards)
        if b is None:
            continue
        for h in iter_holes(b):
            node = f"{inst['id']}:{strip_of(h, b)}"
            if node in dsu.p:
                hole_net[f"{inst['id']}:{h}"] = names[dsu.find(node)]
    for p in parts_out:
        p["pins"] = [(n, names[dsu.find(node)]) for n, node in p["pins"]]
    return {"nets": nets, "hole_net": hole_net, "parts": parts_out}


# ---------------------------------------------------------------- SPICE

_UNITS = [("мк", "u"), ("μ", "u"), ("µ", "u"), ("М", "Meg"), ("к", "k"), ("К", "k"),
          ("м", "m"), ("н", "n"), ("п", "p")]


def spice_value(v) -> str:
    s = str(v).strip().replace(",", ".").replace(" ", "")
    for suf in ("Ом", "Ohm", "ohm", "Ω", "Ф", "F", "В", "V"):
        if s.endswith(suf) and len(s) > len(suf):
            s = s[: -len(suf)]
    for a, b in _UNITS:
        s = s.replace(a, b)
    return s or "1"


def to_spice(s: dict, boards: dict) -> str:
    nl = netlist(s, boards)
    out = [f"* {s.get('name', '')}",
           "* Сгенерировано tools/breadboard (bb.py netlist --spice). Цепь 0 — земля.",
           "* Подключите модели сами, например: .include LM358.lib (подсхема, выводы 1..8 = ножки DIP)", ""]
    models = set()
    for p in nl["parts"]:
        pid = re.sub(r"[^0-9A-Za-z_]", "_", f"{p['inst']}_{p['id']}".replace("′", "p").replace("'", "p"))
        pins = [n for _, n in p["pins"]]
        k = p["kind"]
        if k == "resistor":
            out.append(f"R{pid} {pins[0]} {pins[1]} {spice_value(p['value'] or '1k')}")
        elif k == "capacitor":
            out.append(f"C{pid} {pins[0]} {pins[1]} {spice_value(p['value'] or '100n')}")
        elif k == "source":
            out.append(f"V{pid} {pins[0]} {pins[1]} DC {spice_value(p['value'] or '5')}")
        elif k in ("diode", "led"):
            m = p["model"] or ("LED" if k == "led" else "D1N4148")
            models.add(m)
            out.append(f"D{pid} {pins[0]} {pins[1]} {m}")
        elif k == "transistor":
            order = dict(p["pins"])
            if all(x in order for x in "CBE"):
                pins = [order["C"], order["B"], order["E"]]
            m = p["model"] or "NPN_GENERIC"
            models.add(m)
            out.append(f"Q{pid} {' '.join(pins)} {m}")
        elif k == "pot":
            v = spice_value(p["value"] or "10k")
            out.append(f"R{pid}a {pins[0]} {pins[1]} {{{v}/2}}")
            out.append(f"R{pid}b {pins[1]} {pins[2]} {{{v}/2}}")
        elif k == "esp32":
            out.append(f"* {p['id']} ({p['preset']}) на {p['inst']}: " + ", ".join(f"{n}={net}" for n, net in p["pins"]))
        else:
            out.append(f"X{pid} {' '.join(pins)} {p['model'] or k.upper()}")
    stock = {"NPN_GENERIC": ".model NPN_GENERIC NPN(IS=1e-14 BF=200)",
             "D1N4148": ".model D1N4148 D(IS=2.5n N=1.75)", "LED": ".model LED D(IS=1e-20 N=1.8)"}
    out += [stock[m] for m in sorted(models) if m in stock]
    out.append(".end")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- файлы

def load_json(path) -> dict:
    import json
    from pathlib import Path
    return json.loads(Path(path).read_text(encoding="utf-8"))


def resolve_boards(s: dict, base_dir) -> tuple[dict, list[str]]:
    """Читает файлы макеток, на которые ссылаются экземпляры (пути относительно base_dir).
    Возвращает ({ссылка: макетка}, [ошибки])."""
    from pathlib import Path
    boards, errors = {}, []
    for inst in s.get("instances", []):
        ref = inst.get("board")
        if not isinstance(ref, str) or ref in boards:
            continue
        try:
            boards[ref] = normalize_board(load_json(Path(base_dir) / ref))
        except (OSError, ValueError) as e:
            errors.append(f"{inst.get('id')}: не читается «{ref}»: {e}")
    return boards, errors


def load_any(path) -> tuple[dict, dict, str]:
    """Файл схемы или макетки -> (схема, {ссылка: макетка}, вид файла)."""
    from pathlib import Path
    data = load_json(path)
    kind = file_kind(data)
    if kind == "schematic":
        s = normalize_schematic(data)
        boards, errs = resolve_boards(s, Path(path).parent)
        if errs:
            raise ProjectError("; ".join(errs))
        return s, boards, kind
    if kind == "board":
        b = normalize_board(data)
        s, boards = single_board_schematic(b)
        return s, boards, kind
    raise ProjectError(f"{path}: это не файл макетки и не файл схемы")

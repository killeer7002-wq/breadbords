"""Перевод схемы/макетки (формат v2, см. FORMAT.md) в плоский список деталей для симуляции.

Только здесь код симуляции знает о формате файлов редактора. Дальше всё работает со списком
{"key": "Экз/Деталь", "inst", "id", "kind", "model", "value", "preset", "sim", "pins": [(ножка, цепь)]}
и настройками sim схемы ({"dt_us": …, "parts": {"Экз/Деталь": {…}}}).
"""
from __future__ import annotations

from .. import model as M


def load(path) -> tuple[dict, dict]:
    """Файл схемы или макетки → (схема, {ссылка: макетка})."""
    s, boards, _ = M.load_any(path)
    return s, boards


def from_request(body: dict) -> tuple[dict, dict]:
    """Тело запроса редактора {schematic, boards} или {board} → (схема, макетки)."""
    if body.get("board") is not None and body.get("schematic") is None:
        return M.single_board_schematic(M.normalize_board(body["board"]))
    s = M.normalize_schematic(body.get("schematic") or {})
    boards = {k: M.normalize_board(v) for k, v in (body.get("boards") or {}).items()}
    return s, boards


def parts_of(s: dict, boards: dict) -> tuple[list[dict], dict, dict]:
    """(детали, sim-настройки схемы, нетлист)."""
    nl = M.netlist(s, boards)
    parts = []
    for p in nl["parts"]:
        inst = p.get("inst") or p.get("board")
        parts.append({"key": f"{inst}/{p['id']}", "inst": inst, "id": p["id"], "kind": p["kind"],
                      "model": p.get("model", ""), "value": p.get("value", ""), "preset": p.get("preset", ""),
                      "sim": p.get("sim") or {}, "pins": [(str(n), net) for n, net in p["pins"]]})
    return parts, dict(s.get("sim") or {}), nl


def port_net(s: dict, boards: dict, nl: dict, ep: str) -> str | None:
    """Цепь выхода «Экз.Выход»."""
    try:
        iid, name = M.split_endpoint(ep)
    except M.ProjectError:
        return None
    inst = M.find_instance(s, iid)
    b = M.board_of(inst, boards) if inst else None
    port = M.find_port(b, name) if b else None
    if not port:
        return None
    return nl["hole_net"].get(f"{iid}:{port['hole']}")

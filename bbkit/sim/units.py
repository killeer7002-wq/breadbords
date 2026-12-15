"""Разбор номиналов: «100к», «4,7мк», «9,3 В», «1M», «2.2nF» → число в СИ."""
from __future__ import annotations

import re

# порядок важен: длинные приставки раньше коротких
_PREFIX = [
    ("Meg", 1e6), ("meg", 1e6), ("МОм", 1e6), ("мк", 1e-6), ("μ", 1e-6), ("µ", 1e-6), ("u", 1e-6),
    ("п", 1e-12), ("p", 1e-12), ("н", 1e-9), ("n", 1e-9), ("м", 1e-3), ("m", 1e-3),
    ("к", 1e3), ("К", 1e3), ("k", 1e3), ("K", 1e3), ("М", 1e6), ("M", 1e6), ("Г", 1e9), ("G", 1e9),
]
_UNITS = ("Ом", "Ohm", "ohm", "Ω", "Ф", "F", "В", "V", "Гц", "Hz", "А", "A", "Вт", "W", "с", "s")
_NUM = re.compile(r"^\s*([-+]?\d+(?:[.,]\d*)?(?:[eE][-+]?\d+)?)\s*(.*?)\s*$")


def parse_value(text, default: float | None = None) -> float | None:
    """'100к' → 1e5, '4,7мк' → 4.7e-6, '9,3 В' → 9.3, '2k2' → 2200. Пусто/непонятно → default."""
    if text is None:
        return default
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip().replace(" ", "")
    if not s:
        return default
    # запись «2k2», «4н7»: приставка вместо запятой
    m = re.match(r"^(\d+)([^\d.,]+?)(\d+)(.*)$", s)
    if m and any(m.group(2) == p for p, _ in _PREFIX):
        s = f"{m.group(1)}.{m.group(3)}{m.group(2)}{m.group(4)}"
    m = _NUM.match(s)
    if not m:
        return default
    num = float(m.group(1).replace(",", "."))
    rest = m.group(2)
    for u in _UNITS:
        if rest.endswith(u) and (len(rest) > len(u) or True):
            rest = rest[: -len(u)]
            break
    if not rest:
        return num
    for p, k in _PREFIX:
        if rest == p:
            return num * k
    return default


def fmt_si(x: float, unit: str = "") -> str:
    """1e5 → '100 к', 1e-7 → '100 н' (для подписей)."""
    if x == 0 or x != x:
        return f"0 {unit}".strip()
    ax = abs(x)
    for k, p in ((1e9, "Г"), (1e6, "М"), (1e3, "к"), (1, ""), (1e-3, "м"), (1e-6, "мк"), (1e-9, "н"), (1e-12, "п")):
        if ax >= k * 0.9999:
            v = x / k
            s = f"{v:.3g}".replace(".", ",")
            return f"{s} {p}{unit}".strip()
    return f"{x:.3g} {unit}".strip()

"""SVG: листы сборки макеток (стиль materials/Схемы.sec/pbit2_layout.png) и схемы.

render_board_sheet(board)          лист сборки одной макетки: 4 панели + спецификация
render_schematic(s, boards, ...)   схема: экземпляры макеток (полностью или блоком) без проводов;
                                   у каждого связанного выхода — плашка «⇄ куда подключён»
"""
from __future__ import annotations

import math
from html import escape

from . import model as M

P = 18.0  # шаг отверстий, px

COL_U = {"L+": 0.0, "L-": 1.0, "R+": 14.8, "R-": 15.8}
for _i, _c in enumerate("abcde"):
    COL_U[_c] = 2.9 + _i
for _i, _c in enumerate("fghij"):
    COL_U[_c] = 8.9 + _i
NUM_L, NUM_R = 1.95, 13.85
LM, TOP = 1.6 * P, 2.4 * P

FONT = "DejaVu Sans, Verdana, Arial, sans-serif"
MONO = "DejaVu Sans Mono, Menlo, Consolas, monospace"

C_WIRE = "#263040"
C_WIRE_PLUS = "#c0392b"
C_RES = "#a0522d"
C_CAP = "#13808a"
C_CHIP = "#263040"
C_TAG = "#7d3c98"
C_RAIL_P = "#e6a19a"
C_RAIL_M = "#9db4d6"
C_HOLE = "#8a929c"
C_GUIDE = "#e7ecf2"

PANELS_CLASSIC = [
    ("1. Микросхемы, транзисторы, провода", {"base"}),
    ("2. Резисторы", {"resistors"}),
    ("3. Конденсаторы", {"capacitors"}),
    ("4. Всё вместе (проверка)", None),
]


def esc(s) -> str:
    return escape(str(s), quote=True)


def text_w(s: str, fs: float) -> float:
    return len(str(s)) * fs * 0.6


fmt_hole = M.pretty_hole


# ------------------------------------------------------------------ геометрия

class Tf:
    """Локальные координаты -> координаты листа: поворот кратно 90° по часовой + сдвиг."""

    def __init__(self, w: float, h: float, rot: int = 0, ox: float = 0.0, oy: float = 0.0):
        self.w, self.h, self.rot, self.ox, self.oy = w, h, rot % 360, ox, oy

    @property
    def size(self):
        return (self.h, self.w) if self.rot in (90, 270) else (self.w, self.h)

    def vec(self, dx, dy):
        r = self.rot
        if r == 90:
            return -dy, dx
        if r == 180:
            return -dx, -dy
        if r == 270:
            return dy, -dx
        return dx, dy

    def pt(self, x, y):
        r = self.rot
        if r == 90:
            x, y = self.h - y, x
        elif r == 180:
            x, y = self.w - x, self.h - y
        elif r == 270:
            x, y = y, self.w - x
        return x + self.ox, y + self.oy

    def rect(self, x0, y0, x1, y1):
        ax, ay = self.pt(x0, y0)
        bx, by = self.pt(x1, y1)
        return min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)


def board_size(board: dict):
    rows = int(board.get("rows", 30))
    return LM + 15.8 * P + 1.6 * P, TOP + (rows - 1) * P + 1.3 * P


def hole_xy(hole: str):
    col, row = M.split_hole(hole)
    return LM + COL_U[col] * P, TOP + (row - 1) * P


# ------------------------------------------------------------------ примитивы

class Svg:
    def __init__(self):
        self.out: list[str] = []

    def add(self, s: str):
        self.out.append(s)

    def line(self, a, b, color, width=2.4, extra=""):
        self.add(f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" '
                 f'stroke="{esc(color)}" stroke-width="{width}" stroke-linecap="round"{extra}/>')

    def circle(self, c, r, fill, extra=""):
        self.add(f'<circle cx="{c[0]:.1f}" cy="{c[1]:.1f}" r="{r}" fill="{esc(fill)}"{extra}/>')

    def rect(self, x, y, w, h, fill, rx=0, extra=""):
        self.add(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" '
                 f'fill="{esc(fill)}"{extra}/>')

    def text(self, p, s, fs=11, color="#222", anchor="middle", weight="normal", family=FONT, extra=""):
        self.add(f'<text x="{p[0]:.1f}" y="{p[1]:.1f}" font-size="{fs}" fill="{esc(color)}" '
                 f'text-anchor="{anchor}" dominant-baseline="central" font-weight="{weight}" '
                 f'font-family="{family}"{extra}>{esc(s)}</text>')

    def badge(self, p, s, color, anchor="middle", fs=10.0, outline=False, border=None):
        """Плашка с текстом; outline — белая с цветной рамкой. Возвращает (x0, x1, y0, y1)."""
        w, h = text_w(s, fs) + 7, fs + 5
        x = p[0] - w / 2 if anchor == "middle" else (p[0] if anchor == "start" else p[0] - w)
        y = p[1] - h / 2
        if outline:
            self.rect(x, y, w, h, "#ffffff", rx=3, extra=f' stroke="{esc(color)}" stroke-width="1"')
            self.text((x + w / 2, p[1] + 0.5), s, fs=fs, color=color)
        else:
            extra = f' stroke="{esc(border)}" stroke-width="1.6"' if border else ""
            self.rect(x, y, w, h, color, rx=3, extra=extra)
            self.text((x + w / 2, p[1] + 0.5), s, fs=fs, color="#fff", weight="bold")
        return x, x + w, y, y + h


def _anchor_for(gdx, gdy):
    if abs(gdx) > abs(gdy):
        return "start" if gdx > 0 else "end"
    return "middle"


def label_off(svg, tf, lp, ldx, ldy, s, fs=10.5, color="#222", weight="normal"):
    """Подпись около локальной точки со смещением в локальной системе; текст горизонтален."""
    gx, gy = tf.vec(ldx, ldy)
    p = tf.pt(*lp)
    svg.text((p[0] + gx, p[1] + gy), s, fs=fs, color=color, anchor=_anchor_for(gx, gy), weight=weight)


def rot_text(svg, tf, lp, ldx, s, fs, color, weight="normal"):
    """Текст, который при повороте 90/270 поворачивается вместе с макеткой (плотные подписи выводов)."""
    if tf.rot in (90, 270):
        gx, gy = tf.vec(ldx, 0)
        p = tf.pt(*lp)
        q = (p[0] + gx, p[1] + gy)
        anchor = "start" if ldx > 0 else ("end" if ldx < 0 else "middle")
        svg.text(q, s, fs=fs, color=color, anchor=anchor, weight=weight,
                 extra=f' transform="rotate({tf.rot} {q[0]:.1f} {q[1]:.1f})"')
    else:
        label_off(svg, tf, lp, ldx, 0, s, fs=fs, color=color, weight=weight)


# ------------------------------------------------------------------ детали

def _part_label(p: dict) -> str:
    s = p.get("id", "")
    if p.get("value"):
        s += f" {p['value']}"
    if p.get("label"):
        s += f" · {p['label']}"
    return s


def _two_pin(svg, tf, p, legs, color, body):
    a = tf.pt(*hole_xy(legs[0][1]))
    b = tf.pt(*hole_xy(legs[1][1]))
    dx, dy = b[0] - a[0], b[1] - a[1]
    ln = math.hypot(dx, dy) or 1.0
    ux, uy = dx / ln, dy / ln
    vx, vy = -uy, ux
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    svg.line(a, b, color, 3.0 if body == "wire" else 2.6)
    svg.circle(a, 3.4, color)
    svg.circle(b, 3.4, color)

    def quad(L, T):
        pts = [(mx + ux * L / 2 + vx * T / 2, my + uy * L / 2 + vy * T / 2),
               (mx + ux * L / 2 - vx * T / 2, my + uy * L / 2 - vy * T / 2),
               (mx - ux * L / 2 - vx * T / 2, my - uy * L / 2 - vy * T / 2),
               (mx - ux * L / 2 + vx * T / 2, my - uy * L / 2 + vy * T / 2)]
        svg.add('<polygon points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in pts) + f'" fill="{esc(color)}"/>')

    if body == "resistor":
        quad(0.78 * P, 0.40 * P)
    elif body == "capacitor":
        quad(0.42 * P, 0.40 * P)
    elif body == "source":
        svg.circle((mx, my), 0.5 * P, "#fff", f' stroke="{esc(color)}" stroke-width="2"')
        svg.text((mx, my), "±", fs=10, color=color, weight="bold")
        svg.circle(a, 4.2, "#c0392b")  # плюс
    elif body in ("diode", "led"):
        s = 0.32 * P
        tip = (mx + ux * s, my + uy * s)
        b1 = (mx - ux * s + vx * s, my - uy * s + vy * s)
        b2 = (mx - ux * s - vx * s, my - uy * s - vy * s)
        svg.add(f'<polygon points="{tip[0]:.1f},{tip[1]:.1f} {b1[0]:.1f},{b1[1]:.1f} {b2[0]:.1f},{b2[1]:.1f}" '
                f'fill="{esc(color)}"/>')
        svg.line((tip[0] + vx * s, tip[1] + vy * s), (tip[0] - vx * s, tip[1] - vy * s), color, 2.4)
        if body == "led":
            svg.circle((mx, my), s * 1.7, "none", f' stroke="{esc(color)}" stroke-width="1.2"')
    text = p.get("id", "") if body == "capacitor" and not p.get("show_value") else _part_label(p)
    fs = 9.5 if body == "wire" else 10
    extra = 0.25 * P if body == "source" else 0
    if abs(ux) < abs(uy):
        svg.text((mx + 0.42 * P + extra, my), text, fs=fs, color=color, anchor="start")
    else:
        svg.text((mx, my - 0.48 * P - extra), text, fs=fs, color=color)


def _wire_color(p, legs):
    if p.get("color"):
        return p["color"]
    return C_WIRE_PLUS if any(h.startswith(("L+", "R+")) for _, h in legs) else C_WIRE


def draw_part(svg, tf, p, legs):
    k = p["kind"]
    if k == "wire":
        _two_pin(svg, tf, p, legs, _wire_color(p, legs), "wire")
    elif k in ("resistor", "capacitor", "source", "diode", "led"):
        default = {"resistor": C_RES, "capacitor": C_CAP, "source": "#7b2d26",
                   "diode": "#495057", "led": "#b22222"}[k]
        _two_pin(svg, tf, p, legs, p.get("color", default), k)
    elif k == "pot":
        color = p.get("color", C_RES)
        pts = [tf.pt(*hole_xy(h)) for _, h in legs]
        cx, cy = sum(x for x, _ in pts) / 3, sum(y for _, y in pts) / 3
        for q in pts:
            svg.line(q, (cx, cy), color, 2.2)
            svg.circle(q, 3.2, color)
        svg.circle((cx, cy), 0.45 * P, color)
        svg.text((cx + 0.6 * P, cy), _part_label(p), fs=10, color=color, anchor="start")
    elif k == "transistor":
        color = p.get("color", C_CHIP)
        for name, h in legs:
            c = tf.pt(*hole_xy(h))
            svg.rect(c[0] - 0.3 * P, c[1] - 0.36 * P, 0.6 * P, 0.72 * P, color, rx=2)
            svg.text((c[0], c[1] + 0.5), name[:2], fs=9.5, color="#fff", weight="bold")
        label_off(svg, tf, hole_xy(legs[len(legs) // 2][1]), 0.45 * P, 0,
                  p.get("id", "") + (" " + p["model"] if p.get("model") else ""), fs=10, color=color)
    elif k == "dip":
        color = p.get("color", C_CHIP)
        half = len(legs) // 2
        a, b, c = hole_xy(legs[0][1]), hole_xy(legs[half - 1][1]), hole_xy(legs[half][1])
        xl, xr = min(a[0], c[0]) + 0.32 * P, max(a[0], c[0]) - 0.32 * P
        y0, y1 = min(a[1], b[1]) - 0.45 * P, max(a[1], b[1]) + 0.45 * P
        x, y, w, h = tf.rect(xl, y0, xr, y1)
        svg.rect(x, y, w, h, color, rx=2)
        svg.circle(tf.pt((xl + xr) / 2, y0 if a[1] <= b[1] else y1), 0.24 * P, "#fff")
        cx, cy = x + w / 2, y + h / 2
        svg.text((cx, cy - (5 if p.get("model") else 0)), p.get("id", ""), fs=12, color="#fff", weight="bold")
        if p.get("model"):
            svg.text((cx, cy + 9), p["model"], fs=8.5, color="#c9d1dc")
        svg.circle(tf.pt(*a), 3.2, "#f4d35e")
    elif k == "esp32":
        d = M.module_def(p)
        color = p.get("color", d.get("color", "#1d3557"))
        nl, nr = len(d["left"]), len(d["right"])
        lc = hole_xy(legs[0][1])
        rc = hole_xy(legs[nl][1]) if nr else (lc[0] + 6 * P, lc[1])
        n = max(nl, nr)
        xl, xr = min(lc[0], rc[0]) - 0.45 * P, max(lc[0], rc[0]) + 0.45 * P
        y0, y1 = lc[1] - 1.3 * P, lc[1] + (n - 1) * P + 1.0 * P
        x, y, w, h = tf.rect(xl, y0, xr, y1)
        svg.rect(x, y, w, h, color, rx=6, extra=' fill-opacity="0.93"')
        rot_text(svg, tf, ((xl + xr) / 2, y0 + 0.62 * P), 0, f"{p.get('id', '')} · {d.get('short', 'ESP32')}", 9.5, "#fff", "bold")
        rot_text(svg, tf, ((xl + xr) / 2, y1 - 0.4 * P), 0, "USB", 8, "#cfd8e3")
        left_is_left = lc[0] <= rc[0]
        for i, (name, hole) in enumerate(legs):
            hp = hole_xy(hole)
            svg.circle(tf.pt(*hp), 3.6, "#e9c46a", ' stroke="#fff" stroke-width="0.8"')
            inward = 0.42 * P if ((i < nl) == left_is_left) else -0.42 * P
            rot_text(svg, tf, hp, inward, name, 8.5, "#fff")


def draw_tag(svg, tf, p):
    try:
        c = tf.pt(*hole_xy(p["at"]))
    except (M.ProjectError, KeyError):
        return
    svg.badge(c, p.get("text") or p.get("id", ""), p.get("color", C_TAG))


def _peer_text(peers: list[str]) -> str:
    if not peers:
        return ""
    s = ", ".join(peers[:2])
    if len(peers) > 2:
        s += f" +{len(peers) - 2}"
    return "⇄ " + s


def _port_title(port):
    t = f"{port.get('name', '')} ({M.PORT_DIRS.get(port.get('dir', ''), M.PORT_DIRS[''])['title']}"
    t += ", управляющий)" if port.get("control") else ")"
    if port.get("note"):
        t += f" — {port['note']}"
    return t


def draw_port(svg, tf, port, extra="", peers=None):
    """Выход на макетке: точка или плашка с именем цвета выхода; при peers — куда подключён."""
    try:
        col, _ = M.split_hole(port["hole"])
        lp = hole_xy(port["hole"])
    except (M.ProjectError, KeyError):
        return
    color = M.port_color(port)
    name = port.get("name", "")
    border = "#111" if port.get("control") else None
    svg.add(f'<g class="port"{extra}><title>{esc(_port_title(port))}</title>')
    c = tf.pt(*lp)
    if col in M.RAILS:
        side = -1 if col.startswith("L") else 1
        xo = (LM + COL_U["L+"] * P - 1.2 * P) if side < 0 else (LM + COL_U["R-"] * P + 1.2 * P)
        start = tf.pt(xo, lp[1])
        svg.line(start, c, color, 1.6)
        gx, gy = tf.vec(side * 3, 0)
        apt = (start[0] + gx, start[1] + gy)
    else:
        # подпись к центральной канавке; у крайних столбцов (a, b, i, j) — наружу
        side = {"a": -1, "b": -1, "i": 1, "j": 1}.get(col, 1 if col in "abcde" else -1)
        if port.get("label_side") in ("left", "right"):
            side = -1 if port["label_side"] == "left" else 1
        gx, gy = tf.vec(side * 0.38 * P, 0)
        apt = (c[0] + gx, c[1] + gy)
    anchor = _anchor_for(gx, gy)
    if port.get("style") == "dot":
        svg.circle(c, 5.2, color, f' stroke="{border or "#fff"}" stroke-width="1.4"')
        svg.text(apt, name, fs=8.5, color=color, anchor=anchor, weight="bold")
        tw = text_w(name, 8.5)
        x0 = apt[0] if anchor == "start" else (apt[0] - tw if anchor == "end" else apt[0] - tw / 2)
        bb = (x0, x0 + tw, apt[1] - 5, apt[1] + 5)
    else:
        bb = svg.badge(apt, name, color, anchor=anchor, fs=9, border=border)
        svg.circle(c, 3.8, color, ' stroke="#fff" stroke-width="1.1"')
    pt = _peer_text(peers or [])
    if pt:
        if anchor == "start":
            svg.badge((bb[1] + 2, (bb[2] + bb[3]) / 2), pt, color, anchor="start", fs=8, outline=True)
        elif anchor == "end":
            svg.badge((bb[0] - 2, (bb[2] + bb[3]) / 2), pt, color, anchor="end", fs=8, outline=True)
        else:
            svg.badge(((bb[0] + bb[1]) / 2, bb[3] + 7), pt, color, anchor="middle", fs=8, outline=True)
    svg.add("</g>")


# ------------------------------------------------------------------ макетка целиком

def draw_board(svg, board, tf, layers=None, interactive=False, inst=None, hole_net=None, peers=None,
               title=None):
    iid = inst or board.get("id", "B")
    w, h = board_size(board)
    x, y, gw, gh = tf.rect(0, 0, w, h)
    da = f' data-i="{esc(iid)}"' if interactive else ""
    svg.add(f'<g class="inst"{da}>')
    svg.rect(x, y, gw, gh, "#ffffff", rx=6, extra=f' stroke="#d5dbe3" stroke-width="1" class="inst-bg"{da}')
    if title:
        svg.text((x + 4, y - 11), title, fs=13, color="#333", anchor="start", weight="bold")
    rows = int(board.get("rows", 30))
    rails = board.get("rails", True)
    ylast = TOP + (rows - 1) * P
    if rails:
        for col, colr in (("L+", C_RAIL_P), ("L-", C_RAIL_M), ("R+", C_RAIL_P), ("R-", C_RAIL_M)):
            xx = LM + COL_U[col] * P
            svg.line(tf.pt(xx, TOP - 0.6 * P), tf.pt(xx, ylast + 0.6 * P), colr, 1.6)
            if board.get("split_rails"):
                ym = TOP + (rows // 2 - 0.5) * P
                svg.line(tf.pt(xx - 4, ym), tf.pt(xx + 4, ym), "#fff", 4)
    for r in range(1, rows + 1):
        yy = TOP + (r - 1) * P
        for c0, c1 in (("a", "e"), ("f", "j")):
            svg.line(tf.pt(LM + COL_U[c0] * P, yy), tf.pt(LM + COL_U[c1] * P, yy), C_GUIDE, 1.2)
    for col in ([*M.RAILS] if rails else []) + list(M.MAIN_COLS):
        color = "#c0392b" if col.endswith("+") else ("#2e5c9a" if col.endswith("-") else "#222")
        label_off(svg, tf, (LM + COL_U[col] * P, TOP - 1.25 * P), 0, 0, fmt_hole(col), fs=11, color=color, weight="bold")
    for r in range(1, rows + 1):
        for u in (NUM_L, NUM_R):
            label_off(svg, tf, (LM + u * P, TOP + (r - 1) * P), 0, 0, str(r), fs=8, color="#666")
    cols = list(M.MAIN_COLS) + (list(M.RAILS) if rails else [])
    for r in range(1, rows + 1):
        for col in cols:
            hole = f"{col}{r}"
            c = tf.pt(*hole_xy(hole))
            if interactive:
                net = (hole_net or {}).get(f"{iid}:{hole}", "")
                svg.add(f'<circle class="hole" cx="{c[0]:.1f}" cy="{c[1]:.1f}" r="2.4" fill="{C_HOLE}" '
                        f'data-i="{esc(iid)}" data-h="{hole}" data-net="{esc(net)}"/>')
            else:
                svg.circle(c, 2.3, C_HOLE)

    order = {"wire": 0, "resistor": 1, "pot": 1, "capacitor": 2, "diode": 2, "led": 2, "source": 2,
             "esp32": 3, "dip": 3, "transistor": 3, "tag": 4}
    for p in sorted(board.get("parts", []), key=lambda p: order.get(p.get("kind"), 5)):
        kind = p.get("kind")
        if kind not in M.PART_KINDS:
            continue
        if layers is not None and M.PART_KINDS[kind]["layer"] not in layers:
            continue
        pa = f' class="part" data-i="{esc(iid)}" data-p="{esc(p.get("id", ""))}"' if interactive else ""
        svg.add(f"<g{pa}>")
        if kind == "tag":
            draw_tag(svg, tf, p)
        else:
            try:
                legs = M.part_legs(p)
                if all(M.hole_exists(board, hh) for _, hh in legs):
                    draw_part(svg, tf, p, legs)
            except M.ProjectError:
                pass
        svg.add("</g>")
    if layers is None or "base" in layers:
        for port in board.get("ports", []):
            ep = f"{iid}.{port.get('name', '')}"
            pe = (peers or {}).get(ep, [])
            extra = ""
            if interactive:
                net = (hole_net or {}).get(f"{iid}:{port.get('hole', '')}", "")
                extra = f' data-port="{esc(ep)}" data-peers="{esc(" ".join(pe))}" data-net="{esc(net)}"'
            draw_port(svg, tf, port, extra, pe if peers is not None else None)
    svg.add("</g>")


# ------------------------------------------------------------------ блок (свёрнутый экземпляр)

def block_ports(board: dict, iid: str, peers: dict) -> list[dict]:
    """Выходы свёрнутого экземпляра: управляющие + все подключённые (иначе — все)."""
    ports = board.get("ports", [])
    shown = [p for p in ports if p.get("control") or peers.get(f"{iid}.{p.get('name')}")]
    return shown or list(ports)


def _block_sides(ports):
    left = [p for p in ports if p.get("dir", "") in ("in", "power", "gnd")]
    return left, [p for p in ports if p not in left]


def block_size(board: dict, iid: str, peers: dict):
    left, right = _block_sides(block_ports(board, iid, peers))
    return 9 * P, (max(len(left), len(right), 1) + 2.2) * P


def draw_block(svg, board, tf, inst, interactive=False, peers=None, hole_net=None):
    peers = peers or {}
    w, h = block_size(board, inst, peers)
    x, y, gw, gh = tf.rect(0, 0, w, h)
    da = f' data-i="{esc(inst)}"' if interactive else ""
    svg.add(f'<g class="inst block"{da}>')
    svg.rect(x, y, gw, gh, "#ffffff", rx=8, extra=f' stroke="#56627a" stroke-width="1.5" class="inst-bg"{da}')
    rot_text(svg, tf, (w / 2, 0.75 * P), 0, inst, 12.5, "#1f2430", "bold")
    sub = board.get("title") or board.get("id", "")
    if len(sub) > 30:
        sub = sub[:29] + "…"
    rot_text(svg, tf, (w / 2, 1.45 * P), 0, sub, 8.5, "#6b7385")
    left, right = _block_sides(block_ports(board, inst, peers))
    for side, lst in ((-1, left), (1, right)):
        for k, port in enumerate(lst):
            lp = ((0 if side < 0 else w), 2.3 * P + k * P)
            c = tf.pt(*lp)
            color = M.port_color(port)
            ep = f"{inst}.{port.get('name', '')}"
            pe = peers.get(ep, [])
            extra = ""
            if interactive:
                net = (hole_net or {}).get(f"{inst}:{port.get('hole', '')}", "")
                extra = f' data-port="{esc(ep)}" data-peers="{esc(" ".join(pe))}" data-net="{esc(net)}"'
            svg.add(f'<g class="port"{extra}><title>{esc(_port_title(port))}</title>')
            svg.circle(c, 5, color, f' stroke="{"#111" if port.get("control") else "#fff"}" stroke-width="1.4"')
            rot_text(svg, tf, lp, -side * 0.5 * P, port.get("name", ""), 9.5, color, "bold")
            if pe:
                gx, gy = tf.vec(side * 0.5 * P, 0)
                svg.badge((c[0] + gx, c[1] + gy), _peer_text(pe), color, anchor=_anchor_for(gx, gy), fs=8, outline=True)
            svg.add("</g>")
    svg.add("</g>")


# ------------------------------------------------------------------ спецификация и листы

def _legend_groups(board: dict):
    groups = {"wire": [], "resistor": [], "capacitor": [], "chip": [], "port": []}
    width = max([len(p.get("id", "")) for p in board.get("parts", [])] + [3]) + 2
    for p in board.get("parts", []):
        k, pid = p.get("kind"), p.get("id", "")
        try:
            legs = M.part_legs(p) if k != "tag" else []
        except M.ProjectError:
            continue
        if k in ("wire", "resistor", "capacitor", "pot", "diode", "led", "source"):
            line = f"{pid:<{width}}" + "—".join(fmt_hole(hh) for _, hh in legs)
            for key in ("value", "label"):
                if p.get(key):
                    line += f"  {p[key]}"
            groups[{"pot": "resistor", "diode": "chip", "led": "chip", "source": "chip"}.get(k, k)].append(line)
        elif k == "dip":
            groups["chip"].append(f"{pid:<{width}}{p.get('model', 'DIP' + str(len(legs)))}, ножка 1 — {fmt_hole(legs[0][1])}")
        elif k == "transistor":
            pins = ", ".join(f"{n} {fmt_hole(hh)}" for n, hh in legs)
            groups["chip"].append(f"{pid:<{width}}{pins}" + (f"  {p['model']}" if p.get("model") else ""))
        elif k == "esp32":
            d = M.module_def(p)
            groups["chip"].append(f"{pid:<{width}}{d['title']}: {d['left'][0]} — {fmt_hole(legs[0][1])}, "
                                  f"{d['right'][0]} — {fmt_hole(legs[len(d['left'])][1])}")
    pw = max([len(pp.get("name", "")) for pp in board.get("ports", [])] + [3]) + 2
    for port in board.get("ports", []):
        line = f"{port.get('name', ''):<{pw}}{fmt_hole(port.get('hole', '')):<6}"
        line += M.PORT_DIRS.get(port.get("dir", ""), M.PORT_DIRS[""])["title"]
        if port.get("control"):
            line += ", управл."
        if port.get("note"):
            line += f"  ({port['note']})"
        groups["port"].append(line)
    out = [("Провода", groups["wire"]), ("Резисторы", groups["resistor"]),
           ("Конденсаторы", groups["capacitor"]), ("Микросхемы, модули, питание", groups["chip"]),
           ("Выходы", groups["port"])]
    return [(t, ls) for t, ls in out if ls]


def _draw_legend(svg, x0, y0, max_w, groups, notes):
    lh, per_col = 15, 14
    x, y_row, row_h = x0, y0, 0.0
    blocks = []
    for title, lines in groups:
        for ci in range(0, len(lines), per_col):
            blocks.append((title if ci == 0 else "", lines[ci:ci + per_col], MONO, 11))
    if notes:
        blocks.append(("Примечания", list(notes), FONT, 11))
    for title, lines, family, f in blocks:
        cw = max([text_w(s, f) for s in lines] + [text_w(title, 13) * 1.15]) + 30
        if x + cw > x0 + max_w and x > x0:
            x, y_row, row_h = x0, y_row + row_h + 16, 0
        if title:
            svg.text((x, y_row), title, fs=13, color="#111", anchor="start", weight="bold")
        for i, s in enumerate(lines):
            svg.text((x, y_row + 24 + i * lh), s, fs=f, color="#222", anchor="start", family=family)
        row_h = max(row_h, 24 + len(lines) * lh)
        x += cw
    return y_row + row_h


def _wrap(w, h, body, minx=0.0, miny=0.0, bg="#ffffff"):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" '
            f'viewBox="{minx:.0f} {miny:.0f} {w:.0f} {h:.0f}" font-family="{FONT}">\n'
            f'<rect x="{minx:.0f}" y="{miny:.0f}" width="{w:.0f}" height="{h:.0f}" fill="{bg}"/>\n{body}\n</svg>\n')


def render_board_sheet(board: dict, panels="classic", rotation: int = 0) -> str:
    """Лист сборки одной макетки (как pbit2_layout.png)."""
    plist = PANELS_CLASSIC if panels == "classic" else [("", None)]
    w, h = board_size(board)
    gw, gh = Tf(w, h, rotation).size
    gap, pad = 3.2 * P, 2.2 * P
    head = 90 if board.get("description") else 64
    sheet_w = pad * 2 + len(plist) * gw + (len(plist) - 1) * gap
    svg = Svg()
    svg.text((sheet_w / 2, 26), board.get("title") or board.get("id", ""), fs=21, color="#111", weight="bold")
    if board.get("description"):
        svg.text((sheet_w / 2, 58), board["description"], fs=12.5, color="#222")
    for i, (ptitle, layers) in enumerate(plist):
        ox = pad + i * (gw + gap)
        if ptitle:
            svg.text((ox + gw / 2, head + 6), ptitle, fs=15, color="#111")
        draw_board(svg, board, Tf(w, h, rotation, ox, head + 26), layers=layers)
    bottom = _draw_legend(svg, pad, head + 26 + gh + 34, sheet_w - 2 * pad, _legend_groups(board),
                          board.get("notes", []))
    return _wrap(sheet_w, bottom + 30, "\n".join(svg.out))


def render_board_interactive(board: dict, hole_net=None) -> str:
    """Одна макетка для редактора (экземпляр = id макетки)."""
    w, h = board_size(board)
    svg = Svg()
    draw_board(svg, board, Tf(w, h, 0, 0, 0), interactive=True, inst=board.get("id", "B"),
               hole_net=hole_net, title=board.get("title") or board.get("id"))
    return _wrap(w + 240, h + 60, "\n".join(svg.out), -120, -40, bg="#f6f7f9")


def instance_tf(inst: dict, board: dict, peers: dict) -> Tf:
    if inst.get("view") == "block":
        w, h = block_size(board, inst["id"], peers)
    else:
        w, h = board_size(board)
    pos = inst.get("position") or [0, 0]
    return Tf(w, h, inst.get("rotation", 0), float(pos[0]), float(pos[1]))


def render_schematic(s: dict, boards: dict, interactive=False, hole_net=None, only=None, margin=60.0,
                     show_peers=True) -> str:
    """Схема: экземпляры на своих местах, без проводов между ними. Каждый связанный выход
    подписан «⇄ Экземпляр.Выход»; в редакторе наведение подсвечивает пару."""
    peers = M.links_of(s)
    items = []
    for inst in s.get("instances", []):
        if only and inst["id"] not in only:
            continue
        b = M.board_of(inst, boards)
        if b is not None:
            items.append((inst, b, instance_tf(inst, b, peers)))
    if not items:
        return _wrap(420, 200, '<text x="210" y="100" text-anchor="middle" fill="#888" font-size="14">'
                     'Пустая схема — добавьте макетку из файла</text>')
    svg = Svg()
    x0s, y0s, x1s, y1s = [], [], [], []
    for inst, b, tf in items:
        gw, gh = tf.size
        x0s.append(tf.ox)
        y0s.append(tf.oy - 26)
        x1s.append(tf.ox + gw)
        y1s.append(tf.oy + gh)
        if inst.get("view") == "block":
            draw_block(svg, b, tf, inst["id"], interactive, peers if show_peers else {}, hole_net)
        else:
            t = f"{inst['id']} · {b.get('title') or b.get('id', '')}"
            draw_board(svg, b, tf, interactive=interactive, inst=inst["id"], hole_net=hole_net,
                       peers=peers if show_peers else None, title=t)
    minx, miny = min(x0s) - margin - 120, min(y0s) - margin
    maxx, maxy = max(x1s) + margin + 120, max(y1s) + margin
    return _wrap(maxx - minx, maxy - miny, "\n".join(svg.out), minx, miny, bg="#f6f7f9")

"""Прогон симуляции и выборка графиков: общее для командной строки и сайта."""
from __future__ import annotations

import math
import threading

import numpy as np

from . import adapt
from .circuit import Circuit, ESP32, digitize, _vnet
from .esp import VirtualESP32


class Run:
    """Схема + записанный отрезок времени (все узлы)."""

    def __init__(self, s: dict, boards: dict, dac: dict | None = None, sim_over: dict | None = None):
        self.s, self.boards = s, boards
        parts, sim, nl = adapt.parts_of(s, boards)
        sim.update(sim_over or {})
        self.parts, self.sim, self.nl = parts, sim, nl
        self.c = Circuit(parts, sim)
        for key, pins in (dac or {}).items():
            esp = self.c.esp(key)
            if not esp:
                continue
            for pin, code in pins.items():
                if pin in esp.codes:
                    esp.codes[pin] = int(code)
                    self.c.engine.set_source(f"{esp.key}:{pin}", esp.dac_volts(pin, int(code)))
        self.tt = None
        self.V = None
        self.lock = threading.RLock()

    def simulate(self, t: float, every: int = 1, settle: bool = True):
        with self.lock:
            if settle:
                self.c.dc()
                self.c._dc_done = True
            self.tt, self.V = self.c.run_record(t, every=every)
        return self

    # ------------------------------------------------------------ описание
    def describe(self) -> dict:
        els = []
        for key, el in self.c.elements.items():
            els.append({"key": key, "kind": el.kind, "model": el.part.get("model", ""),
                        "value": el.part.get("value", ""), "params": _jsonable(el.params),
                        "pins": el.pins, "probes": [[pid, title, unit] for pid, title, unit, _ in el.probes(self.c.ctx)]})
        out = {"elements": els, "nets": self.c.nets, "warnings": self.c.warnings,
               "nodes": self.c.engine.n, "dt": self.c.engine.dt, "regions": self.c.engine.regions_built}
        if self.V is not None:
            out["t0"], out["t1"] = float(self.tt[0]), float(self.tt[-1])
            out["net_mean"] = {n: round(float(self.c.net_trace(n, self.V).mean()), 4) for n in self.c.nets}
        esps = []
        for key, el in self.c.elements.items():
            if isinstance(el, ESP32):
                esps.append({"key": key, "codes": el.codes, "volts": {p: round(el.dac_volts(p, c), 4)
                                                                       for p, c in el.codes.items()}})
        out["esp"] = esps
        return out

    # ------------------------------------------------------------ щупы
    def resolve(self, item: dict) -> list:
        """Запрос щупа → [(id, подпись, единица, функция(V))]."""
        c = self.c
        if "part" in item:
            key = item["part"]
            if key not in c.elements:     # «P1/R1» или просто «R1» в единственном экземпляре
                cands = [k for k in c.elements if k.endswith("/" + key)]
                key = cands[0] if cands else key
            pr = c.probe_list(key)
            only = item.get("probe")
            return [(f"{key}:{pid}", f"{key} · {title}", unit, fn) for pid, title, unit, fn in pr
                    if not only or pid == only]
        net = item.get("net")
        label = net
        if "port" in item:
            net = adapt.port_net(self.s, self.boards, self.nl, item["port"])
            label = f"{item['port']} ({net})"
        elif "hole" in item:
            net = self.nl["hole_net"].get(item["hole"])
            label = f"{item['hole']} ({net})"
        if not net:
            return []
        out = [(f"net:{net}", f"U {label}", "В", _vnet(c.ctx, net))]
        # если цепь заходит на вход GPIO ESP32 — добавить логический уровень
        for key, el in c.elements.items():
            if isinstance(el, ESP32):
                for pname, pnet in el.pins:
                    if pnet == net and pname.upper().startswith("IO") and pname not in el.codes:
                        p = el.params
                        f = _vnet(c.ctx, net)
                        out.append((f"dig:{net}", f"{key}.{pname}: логический уровень", "лог",
                                    (lambda f, p: lambda V: digitize(f(V), p["gpio_vth"], p["gpio_hyst"]).astype(np.float32))(f, p)))
        return out

    def traces(self, items: list[dict], max_points: int = 2000, spectrum: bool = False) -> list[dict]:
        if self.V is None:
            raise ValueError("сначала запустите симуляцию")
        out = []
        dt = float(self.tt[1] - self.tt[0]) if len(self.tt) > 1 else self.c.engine.dt
        for item in items:
            for pid, title, unit, fn in self.resolve(item):
                y = np.asarray(fn(self.V), dtype=np.float64)
                tr = {"id": pid, "title": title, "unit": unit, "stats": _stats(y, unit, dt)}
                tr.update(_decimate(self.tt, y, max_points))
                if spectrum and unit != "лог":
                    tr["psd"] = _psd(y, dt)
                out.append(tr)
        return out


def _jsonable(d):
    return {k: (v if not isinstance(v, float) or math.isfinite(v) else None) for k, v in d.items()}


def _stats(y, unit, dt):
    st = {"mean": float(y.mean()), "std": float(y.std()), "min": float(y.min()), "max": float(y.max())}
    if unit == "лог":
        edges = int(np.count_nonzero(np.diff(y)))
        T = len(y) * dt
        st.update(p1=float(y.mean()), edges=edges, rate_hz=edges / T if T else 0.0,
                  tau_us=(T / edges * 1e6) if edges else None)
    return st


def _decimate(tt, y, n):
    if len(y) <= n:
        return {"t": tt.tolist(), "y": y.tolist()}
    k = int(math.ceil(len(y) / n))
    m = len(y) // k
    yy = y[: m * k].reshape(m, k)
    return {"t": tt[: m * k: k].tolist(), "ymin": yy.min(1).tolist(), "ymax": yy.max(1).tolist(),
            "y": yy.mean(1).tolist()}


def _psd(y, dt, nseg=4096, npts=300):
    """Спектральная плотность (Уэлч, окно Ханна), В²/Гц, на логарифмической сетке частот."""
    y = y - y.mean()
    nseg = min(nseg, len(y))
    if nseg < 16:
        return None
    w = np.hanning(nseg)
    step = nseg // 2
    acc, cnt = 0, 0
    for i in range(0, len(y) - nseg + 1, step):
        f = np.fft.rfft(y[i:i + nseg] * w)
        acc = acc + np.abs(f) ** 2
        cnt += 1
    psd = acc / cnt * 2 * dt / (w ** 2).sum()
    fr = np.fft.rfftfreq(nseg, dt)
    fr, psd = fr[1:], psd[1:]
    grid = np.unique(np.geomspace(1, len(fr), npts).astype(int) - 1)
    return {"f": fr[grid].tolist(), "p": psd[grid].tolist()}


class Stand:
    """Виртуальный стенд в процессе сервера: схема + VirtualESP32 + псевдотерминал."""

    def __init__(self, run: Run, esp_key: str | None = None, link: str | None = None):
        from .vserial import PtyPort
        self.run = run
        self.v = VirtualESP32(run.c, esp_key)
        self.port = PtyPort(self.v, link=link)

    def snapshot(self, t: float):
        """Записать t секунд живой схемы (между командами программы) — для графиков."""
        with self.v.lock:
            self.run.tt, self.run.V = self.run.c.run_record(t)
        return self.run

    def status(self):
        st = self.v.status()
        st["port"] = self.port.name
        st["tty"] = self.port.path
        return st

    def close(self):
        self.port.close()

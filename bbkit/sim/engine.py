"""Движок переходного процесса: узловой анализ (MNA без ветвей), неявный Эйлер, кусочно-линейные приборы.

Схема собирается из простых кирпичей (см. Builder):

* проводимости и линейные управляемые токи → постоянная матрица G;
* ёмкости → матрица C (в шаге даёт C/dt);
* источники напряжения — эквивалент Нортона (проводимость + ток g·V); значения V лежат в векторе s
  и меняются событиями (например, команда set у ЦАП);
* «приводы» — токи, которые меняются на каждом шаге: белый шум (плотность А/√Гц), телеграфный шум,
  синус (пульсации источника). Привод может работать только в части участков прибора
  (лавинный шум есть, только пока переход в пробое);
* кусочно-линейные приборы (диод, переходы транзистора, насыщение и скорость нарастания ОУ):
  управляющая величина y = w·x + w0, до двух точек излома, на каждом участке — свои добавки к G и b.

Шаг: x' = Ainv·(C/dt·x + b_участков + B_s·s + B_d·d(t)), где Ainv зависит только от набора участков
всех приборов. Обратные матрицы кэшируются по этому набору, так что шаг — это два умножения
матрицы на вектор. Если после шага какой-то прибор вышел за свой участок, шаг пересчитывается
с новым набором (как итерации Ньютона для кусочно-линейной схемы).
"""
from __future__ import annotations

import math
from collections import OrderedDict

import numpy as np

GMIN = 1e-9          # проводимость каждого узла на землю, чтобы висящие узлы не делали матрицу вырожденной
INF = float("inf")
K_BOLTZ = 1.380649e-23


# ---------------------------------------------------------------- ускоритель на C
_FAST = None
_FAST_ERR = ""


def _load_fast():
    """Собрать и загрузить fastloop.c (один раз, в ~/.cache/pbit-sim). None, если не вышло."""
    global _FAST, _FAST_ERR
    if _FAST is not None or _FAST_ERR:
        return _FAST
    import ctypes
    import hashlib
    import os
    import subprocess
    from pathlib import Path
    if os.environ.get("PBIT_SIM_NOFAST"):
        _FAST_ERR = "отключён PBIT_SIM_NOFAST"
        return None
    src = Path(__file__).with_name("fastloop.c")
    try:
        code = src.read_bytes()
        tag = hashlib.sha1(code).hexdigest()[:12]
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "pbit-sim"
        cache.mkdir(parents=True, exist_ok=True)
        so = cache / f"fastloop-{tag}.so"
        if not so.exists():
            tmp = so.with_suffix(f".{os.getpid()}.tmp")
            cc = os.environ.get("CC", "cc")
            subprocess.run([cc, "-O3", "-shared", "-fPIC", "-o", str(tmp), str(src)], check=True,
                           capture_output=True, timeout=60)
            tmp.replace(so)
        lib = ctypes.CDLL(str(so))
        P = ctypes.POINTER(ctypes.c_double)
        lib.run_block.restype = ctypes.c_int
        V = ctypes.c_void_p
        lib.run_block.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, V, V, V, V, V, V, V, V, V,
                                  ctypes.c_int, V, ctypes.c_int, V, ctypes.c_int, ctypes.c_long, V, V, V,
                                  ctypes.c_int, V, V]
        _FAST = lib
    except (OSError, subprocess.SubprocessError) as e:
        _FAST_ERR = f"{type(e).__name__}: {e}"
        _FAST = None
    return _FAST


def fast_status() -> str:
    _load_fast()
    return "C" if _FAST is not None else f"numpy ({_FAST_ERR})"


class Stamp:
    """Добавки одного участка прибора (или постоянной части схемы) к матрице G и вектору b."""

    __slots__ = ("g", "b")

    def __init__(self):
        self.g: dict[tuple[int, int], float] = {}
        self.b: dict[int, float] = {}

    def G(self, i, j, v):
        if i >= 0 and j >= 0 and v:
            self.g[(i, j)] = self.g.get((i, j), 0.0) + v

    def B(self, i, v):
        if i >= 0 and v:
            self.b[i] = self.b.get(i, 0.0) + v

    # ток I = Σ coef_j·v_j + const течёт из узла frm в узел to через прибор
    def current(self, frm, to, coefs: dict, const=0.0):
        for j, c in coefs.items():
            self.G(frm, j, c)
            self.G(to, j, -c)
        self.B(frm, -const)
        self.B(to, const)

    def conductance(self, a, b, g):
        self.current(a, b, {a: g, b: -g})

    def triplets(self):
        if self.g:
            ij = np.array(list(self.g.keys()), dtype=np.int64)
            v = np.array(list(self.g.values()))
            r, c = ij[:, 0], ij[:, 1]
        else:
            r = c = np.zeros(0, np.int64)
            v = np.zeros(0)
        bi = np.array(list(self.b.keys()), dtype=np.int64)
        bv = np.array(list(self.b.values()), dtype=float)
        return r, c, v, bi, bv


class Builder:
    """Собирает схему: узлы, элементы, приборы. Земля — узел с индексом −1."""

    def __init__(self):
        self.nodes: dict[str, int] = {}
        self.node_names: list[str] = []
        self.base = Stamp()
        self.caps: dict[tuple[int, int], float] = {}
        self.sources: list[dict] = []
        self.drives: list[dict] = []
        self.devices: list[dict] = []

    # --- узлы
    def node(self, name: str) -> int:
        if name in ("0", "", None):
            return -1
        if name not in self.nodes:
            self.nodes[name] = len(self.node_names)
            self.node_names.append(name)
        return self.nodes[name]

    # --- линейные элементы
    def conductance(self, a, b, g):
        self.base.conductance(a, b, g)

    def capacitor(self, a, b, c):
        for i, j, s in ((a, a, 1), (b, b, 1), (a, b, -1), (b, a, -1)):
            if i >= 0 and j >= 0:
                self.caps[(i, j)] = self.caps.get((i, j), 0.0) + s * c

    def source(self, name: str, p: int, n: int, g: float, value: float) -> int:
        """Источник напряжения value между p(+) и n(−) с внутренней проводимостью g. Возвращает номер."""
        self.base.conductance(p, n, g)
        self.sources.append({"name": name, "p": p, "n": n, "g": g, "value": float(value)})
        return len(self.sources) - 1

    def drive(self, a: int, b: int, kind: str, gate=None, **kw) -> int:
        """Переменный ток из узла a в узел b. kind: white (density А/√Гц), rtn (amp А, rate Гц),
        sine (amp А, freq Гц). gate=(номер прибора, {участки}) — ток есть только на этих участках."""
        self.drives.append({"a": a, "b": b, "kind": kind, "gate": gate, **kw})
        return len(self.drives) - 1

    def device(self, w: dict, w0: float, bps: tuple, stamps: list, name: str = "") -> int:
        """Кусочно-линейный прибор: y = Σ w_j·v_j + w0; bps — 1 или 2 точки излома по возрастанию;
        stamps — Stamp на каждый участок (len(bps)+1)."""
        assert len(stamps) == len(bps) + 1
        bp = list(bps) + [INF] * (2 - len(bps))
        self.devices.append({"w": w, "w0": w0, "bp": bp, "stamps": stamps, "name": name})
        return len(self.devices) - 1


class _Region:
    __slots__ = ("M", "Ms", "m0", "act", "lo", "hi", "u", "u_ver", "seg", "addr")


class Engine:
    def __init__(self, bld: Builder, dt: float, seed: int = 1, temp_c: float = 25.0):
        self.bld = bld
        self.n = n = len(bld.node_names)
        self.names = list(bld.node_names)
        self.dt = float(dt)
        self.rng = np.random.default_rng(seed)
        self.temp_k = temp_c + 273.15
        # постоянная часть
        r, c, v, bi, bv = bld.base.triplets()
        self.G0 = np.zeros((n, n))
        np.add.at(self.G0, (r, c), v)
        self.G0[np.diag_indices(n)] += GMIN
        self.b0 = np.zeros(n)
        np.add.at(self.b0, bi, bv)
        self.Cm = np.zeros((n, n))
        for (i, j), cv in bld.caps.items():
            self.Cm[i, j] += cv
        # источники
        ns = len(bld.sources)
        self.Bs = np.zeros((n, max(ns, 1)))
        self.s = np.zeros(max(ns, 1))
        self.src_index = {}
        for k, s in enumerate(bld.sources):
            if s["p"] >= 0:
                self.Bs[s["p"], k] += s["g"]
            if s["n"] >= 0:
                self.Bs[s["n"], k] -= s["g"]
            self.s[k] = s["value"]
            self.src_index[s["name"]] = k
        self.s_ver = 0
        # приводы
        nd = len(bld.drives)
        self.nd = nd
        self.Bd = np.zeros((n, max(nd, 1)))
        for k, d in enumerate(bld.drives):
            if d["a"] >= 0:
                self.Bd[d["a"], k] -= 1.0
            if d["b"] >= 0:
                self.Bd[d["b"], k] += 1.0
        self._rtn_state = np.zeros(max(nd, 1))
        # приборы
        self.ndev = nd_ = len(bld.devices)
        self.W = np.zeros((max(nd_, 1), n))
        self.w0 = np.zeros(max(nd_, 1))
        self.BP = np.full((max(nd_, 1), 2), INF)
        self.dev_trip = []
        for k, d in enumerate(bld.devices):
            for j, cf in d["w"].items():
                if j >= 0:
                    self.W[k, j] += cf
            self.w0[k] = d["w0"]
            self.BP[k] = d["bp"]
            self.dev_trip.append([st.triplets() for st in d["stamps"]])
        if nd_ == 0:
            self.BP[:] = INF
            self.W[:] = 0
        self.seg = np.zeros(max(nd_, 1), np.int8)
        self._cache: OrderedDict = OrderedDict()
        self.cache_max = 4000
        self.x = np.zeros(n)
        self.t = 0.0
        self.step_count = 0
        self._batch = None
        self._bi = 0
        self.batch_len = 2048
        self.regions_built = 0

    # ------------------------------------------------------------ источники
    def set_source(self, name: str, value: float):
        k = self.src_index[name]
        if self.s[k] != value:
            self.s[k] = value
            self.s_ver += 1

    def get_source(self, name: str) -> float:
        return float(self.s[self.src_index[name]])

    # ------------------------------------------------------------ участки
    def _segments(self, y):
        return ((y > self.BP[:, 0]).astype(np.int8) + (y > self.BP[:, 1])).astype(np.int8)

    def _assemble(self, seg, dt):
        A = self.G0.copy()
        b = self.b0.copy()
        for k in range(self.ndev):
            r, c, v, bi, bv = self.dev_trip[k][int(seg[k])]
            if len(v):
                np.add.at(A, (r, c), v)
            if len(bv):
                np.add.at(b, bi, bv)
        if dt:
            A += self.Cm / dt
        return A, b

    def _gate(self, seg):
        act = np.ones(max(self.nd, 1))
        for k, d in enumerate(self.bld.drives):
            g = d.get("gate")
            if g is not None:
                act[k] = 1.0 if int(seg[g[0]]) in g[1] else 0.0
        return act

    def _region(self, seg, dt=None):
        dt = self.dt if dt is None else dt
        key = (dt, seg.tobytes())
        R = self._cache.get(key)
        if R is not None:
            self._cache.move_to_end(key)
            return R
        A, b = self._assemble(seg, dt)
        try:
            Ainv = np.linalg.inv(A)
        except np.linalg.LinAlgError:
            Ainv = np.linalg.pinv(A)
        R = _Region()
        if dt:
            R.M = np.ascontiguousarray(np.hstack([Ainv @ (self.Cm / dt), Ainv @ self.Bd]))
        else:
            R.M = np.ascontiguousarray(np.hstack([np.zeros((self.n, self.n)), Ainv @ self.Bd]))
        R.Ms = Ainv @ self.Bs
        R.m0 = Ainv @ b
        R.act = self._gate(seg)
        lo = np.where(seg == 0, -INF, np.where(seg == 1, self.BP[:, 0], self.BP[:, 1]))
        hi = np.where(seg == 0, self.BP[:, 0], np.where(seg == 1, self.BP[:, 1], INF))
        R.lo, R.hi = lo, hi
        R.u = None
        R.u_ver = -1
        R.addr = None
        R.seg = seg.copy()
        self._cache[key] = R
        self.regions_built += 1
        if len(self._cache) > self.cache_max:
            self._cache.popitem(last=False)
        return R

    def _u(self, R):
        if R.u_ver != self.s_ver:
            R.u = R.Ms @ self.s + R.m0
            R.u_ver = self.s_ver
        return R.u

    # ------------------------------------------------------------ рабочая точка
    def dc(self):
        """Рабочая точка: включаем питание и досчитываем без шума, увеличивая шаг (1 мкс … 1 мс).
        Для кусочно-линейной схемы это надёжнее прямого решения по постоянному току."""
        for dt, steps in ((1e-7, 50), (1e-6, 100), (1e-5, 100), (1e-4, 200), (1e-3, 2000), (1e-4, 50), (1e-5, 50)):
            self.run(steps, dt=dt, noise=False)
        self.t = 0.0
        return self.x

    def settle(self, t: float, dt: float | None = None):
        """Досчитать t секунд крупным шагом без шума (рабочая точка с учётом ёмкостей)."""
        dt = dt or max(self.dt, 1e-5)
        steps = max(1, int(math.ceil(t / dt)))
        self.run(steps, dt=dt, noise=False)

    # ------------------------------------------------------------ шум
    def _new_batch(self, B):
        nd = max(self.nd, 1)
        out = np.zeros((B, nd))
        dt = self.dt
        t0 = self.step_count
        for k, d in enumerate(self.bld.drives):
            kind = d["kind"]
            if kind == "white":
                sig = d["density"] * math.sqrt(1.0 / (2 * dt))
                if sig:
                    out[:, k] = self.rng.standard_normal(B) * sig
            elif kind == "rtn":
                p = min(1.0, d["rate"] * dt)
                flips = self.rng.random(B) < p
                st = (np.cumsum(flips) + self._rtn_state[k]) % 2
                self._rtn_state[k] = st[-1] if B else self._rtn_state[k]
                out[:, k] = st * d["amp"]
            elif kind == "sine":
                tt = (t0 + np.arange(B)) * dt
                out[:, k] = d["amp"] * np.sin(2 * math.pi * d["freq"] * tt + d.get("phase", 0.0))
        return out

    # ------------------------------------------------------------ переходный процесс
    def run(self, steps: int, rec=None, rec_all: bool = False, dt: float | None = None, noise: bool = True,
            every: int = 1):
        """Сделать steps шагов. rec — индексы узлов для записи (каждый every-й шаг);
        rec_all — записать все узлы. Возвращает массив (шаги/every × узлы) float64 или None."""
        dt_run = self.dt if dt is None else dt
        coarse = dt_run != self.dt
        n = self.n
        nd = max(self.nd, 1)
        if rec_all:
            rec = np.arange(n)
        out = None
        if rec is not None:
            rec = np.ascontiguousarray(rec, dtype=np.int64)
            out = np.empty(((steps + every - 1) // every, len(rec)), np.float64)
        use_noise = noise and not coarse and self.nd > 0
        lib = _load_fast() if self.ndev else None
        x = np.ascontiguousarray(self.x, dtype=np.float64).copy()
        R = self._region(self.seg, dt_run)
        u = self._u(R)
        z = np.zeros(n + nd)
        xn = np.zeros(n)
        zero_row = np.zeros(nd)
        batch, bi = (self._batch, self._bi) if use_noise else (None, 0)
        k = 0
        if lib is not None:
            x, R = self._run_fast(lib, R, u, x, steps, rec, out, every, use_noise, batch, bi, dt_run)
            batch, bi = self._batch, self._bi
            k = steps
        while k < steps:
            if use_noise and (batch is None or bi >= len(batch)):
                batch = self._new_batch(self.batch_len)
                bi = 0
            row = batch[bi] if use_noise else zero_row
            if use_noise:
                bi += 1
            z[:n] = x
            np.multiply(row, R.act, out=z[n:])
            xs = R.M @ z + u
            if self.ndev:
                y = self.W @ xs + self.w0
                if ((y - R.lo) * (y - R.hi) > 0).any():
                    for _ in range(16):
                        seg = self._segments(y)
                        R = self._region(seg, dt_run)
                        u = self._u(R)
                        np.multiply(row, R.act, out=z[n:])
                        xs = R.M @ z + u
                        y = self.W @ xs + self.w0
                        if not ((y - R.lo) * (y - R.hi) > 0).any():
                            break
            x = xs
            if out is not None and k % every == 0:
                out[k // every] = x[rec]
            k += 1
        self.x = x
        if self.ndev:
            self.seg = R.seg.copy()
        if use_noise:
            self._batch, self._bi = batch, bi
        self.t += steps * dt_run
        if not coarse:
            self.step_count += steps
        return out

    def _run_fast(self, lib, R, u, x, steps, rec, out, every, use_noise, batch, bi, dt_run):
        """Цикл на C: C делает шаги, пока приборы на своих участках; смену участков решает Python."""
        n, nd, ndev = self.n, max(self.nd, 1), self.ndev
        W = np.ascontiguousarray(self.W)
        w0 = np.ascontiguousarray(self.w0)
        z = np.zeros(n + nd)
        xn = np.zeros(n)
        y = np.zeros(max(ndev, 1))
        x = np.ascontiguousarray(x)
        Wp, w0p, xp, zp, xnp, yp = W.ctypes.data, w0.ctypes.data, x.ctypes.data, z.ctypes.data, xn.ctypes.data, y.ctypes.data
        recp = rec.ctypes.data if rec is not None else None
        outp = out.ctypes.data if out is not None else None
        nrec = len(rec) if rec is not None else 0
        bp = np.ascontiguousarray(self.BP)
        segbuf = np.zeros(max(ndev, 1), np.int8)
        bpp, segp = bp.ctypes.data, segbuf.ctypes.data
        cache = self._cache
        k, tries = 0, 0
        run_block = lib.run_block
        Ra = self._addr(R, u)
        while k < steps:
            if use_noise:
                if batch is None or bi >= len(batch):
                    batch = self._new_batch(self.batch_len)
                    bi = 0
                m = min(steps - k, len(batch) - bi)
                nzp = batch.ctypes.data + bi * nd * 8
            else:
                m, nzp = steps - k, None
            done = run_block(n, nd, ndev, Ra[0], Ra[1], Wp, w0p, Ra[2], Ra[3], xp, nzp, Ra[4], m, recp, nrec,
                             outp, every, k, zp, xnp, yp, 1 if tries >= 16 else 0, bpp, segp)
            k += done
            if use_noise:
                bi += done
            if done == m:
                tries = 0
                continue
            # прибор сменил участок: новые матрицы (из кэша) и тот же шаг заново
            tries = tries + 1 if done == 0 else 1
            R = cache.get((dt_run, segbuf.tobytes()))
            if R is None:
                R = self._region(segbuf.copy(), dt_run)
            u = self._u(R)
            Ra = self._addr(R, u)
        self._batch, self._bi = batch, bi
        return x, R

    @staticmethod
    def _addr(R, u):
        a = getattr(R, "addr", None)
        if a is None or a[1] != u.ctypes.data:
            a = R.addr = (R.M.ctypes.data, u.ctypes.data, R.lo.ctypes.data, R.hi.ctypes.data, R.act.ctypes.data)
        return a

    def node_index(self, name: str) -> int:
        return self.bld.nodes.get(name, -1)

    def voltage(self, name: str) -> float:
        i = self.node_index(name)
        return 0.0 if i < 0 else float(self.x[i])

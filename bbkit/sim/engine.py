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
            subprocess.run([cc, "-O3", "-shared", "-fPIC", "-o", str(tmp), str(src), "-lm"], check=True,
                           capture_output=True, timeout=60)
            tmp.replace(so)
        lib = ctypes.CDLL(str(so))
        P = ctypes.POINTER(ctypes.c_double)
        lib.run_block.restype = ctypes.c_int
        V = ctypes.c_void_p
        lib.run_block.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, V, V, V, V, V, V, V, V, V,
                                  ctypes.c_int, V, ctypes.c_int, V, ctypes.c_int, ctypes.c_long, V, V, V,
                                  ctypes.c_int, V, V]
        if hasattr(lib, "run_block3"):
            I = ctypes.c_int
            L = ctypes.c_long
            lib.run_block3.restype = I
            lib.run_block3.argtypes = ([I, I, I, I, I, V, I, V, V, V, I, V, V, V,       # размеры, S, CT, BT
                                        V, V, I, V, I, V, I, L, V, V, V, V,            # x, шум, запись, буферы
                                        I, V, V, V] + [V] * 9 + [V,                    # участки, ключи, указатели
                                        V, V, I, V, L, V, V, I, V, L,                  # W, источники, хэш, отметки
                                        I, V, V, V, V, V])                             # белый шум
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


def _seg_hash(seg) -> int:
    """FNV-1a по байтам набора участков (как seg_hash в fastloop.c)."""
    h = 2166136261
    for b in np.asarray(seg, np.int8).tobytes():
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def _hash_put(T, i):
    """Положить слот i в хэш-таблицу T["hash"] (открытая адресация, размер — степень двойки)."""
    H = T["hash"]
    m = len(H) - 1
    h = int(T["h"][i]) & m
    while H[h] >= 0:
        h = (h + 1) & m
    H[h] = i


class _Region:
    __slots__ = ("M", "Ms", "m0", "act", "lo", "hi", "u", "u_ver", "seg", "addr", "dt", "G", "Q", "U", "slot")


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
        wk = [k for k, d in enumerate(bld.drives) if d["kind"] == "white" and d["density"]]
        self._white_k = np.array(wk, np.int64)
        self._white_sig = np.array([bld.drives[k]["density"] for k in wk], np.float64)
        self._rtn_state = np.zeros(max(nd, 1))
        self._rtn_rem: dict = {}
        self._pink_bank: dict = {}
        self.slow: list = []          # медленные изменения источников (дрейф): см. add_drift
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
        self.cache_max = 4000           # наборов участков в кэше, не больше
        self.cache_mb = 400.0           # и не больше стольких мегабайт
        self._cap = None
        self._tabs: dict = {}
        self._tick = 0                  # счётчик шагов для отметок использования наборов
        self.x = np.zeros(n)
        self.t = 0.0
        self.step_count = 0
        self._batch = None
        self._batch_white = True
        # генератор белого шума в C (xoshiro256**, зиккурат); начальное состояние — из seed
        self._xo = self.rng.integers(1, 2 ** 63, size=4, dtype=np.uint64)
        self._eta = np.zeros(max(nd, 1))
        self._bi = 0
        self.batch_len = 2048
        self.regions_built = 0
        self._evicted = 0
        # приведённая форма для run_block3. Новые напряжения x' = A⁻¹·(Cm/dt·x + Bd·шум) + u, и правая
        # часть отлична от нуля только в узлах Tn (там, где есть ёмкости и шумовые приводы), а из x нужны
        # только узлы с ёмкостями S. Поэтому на шаге считаются лишь входы приборов и узлы S —
        # (приборы + |S|) × |Tn| умножений вместо n × (n + приводы); остальные узлы — по требованию.
        self._S = np.flatnonzero(np.abs(self.Cm).sum(0) > 0).astype(np.int64)
        rows_c = np.flatnonzero(np.abs(self.Cm).sum(1) > 0)
        rows_d = np.flatnonzero(np.abs(self.Bd[:, :nd]).sum(1) > 0) if nd else np.zeros(0, np.int64)
        self._Tn = np.union1d(rows_c, rows_d).astype(np.int64)
        sub = self.Cm[np.ix_(self._Tn, self._S)]
        r_, c_ = np.nonzero(sub)
        self._CT = (r_.astype(np.int32), c_.astype(np.int32), sub[r_, c_].astype(np.float64))
        sub = self.Bd[self._Tn][:, :nd] if nd else np.zeros((len(self._Tn), 0))
        r_, c_ = np.nonzero(sub)
        self._BT = (np.ascontiguousarray(r_, np.int32), np.ascontiguousarray(c_, np.int32),
                    np.ascontiguousarray(sub[r_, c_], np.float64))
        self._CT_dt: dict = {}

    # ------------------------------------------------------------ источники
    def set_source(self, name: str, value: float):
        """Задать номинал источника (если у него есть дрейф — значение = номинал + текущий дрейф)."""
        k = self.src_index[name]
        for d in self.slow:
            if d["k"] == k:
                d["nom"] = float(value)
                value = value + d["x"]
                break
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
            if R.slot >= 0:
                self._tabs[dt]["stamp"][R.slot] = self._tick
            return R
        A, b = self._assemble(seg, dt)
        try:
            Ainv = np.linalg.inv(A)
        except np.linalg.LinAlgError:
            Ainv = np.linalg.pinv(A)
        R = _Region()
        R.Ms = np.ascontiguousarray(Ainv @ self.Bs)
        R.m0 = Ainv @ b
        if dt and len(self._Tn):
            R.G = np.ascontiguousarray(Ainv[:, self._Tn])
            # хранится транспонированной (столбец на узел Tn): в C это сложение векторов, оно векторизуется
            R.Q = np.ascontiguousarray(np.vstack([self.W[:self.ndev] @ R.G, R.G[self._S]]).T)
        else:
            R.G = R.Q = None
        R.M = None
        if R.Q is None or not self.ndev or _load_fast() is None:    # полная матрица — только для запасных способов счёта
            if dt:
                R.M = np.ascontiguousarray(np.hstack([Ainv @ (self.Cm / dt), Ainv @ self.Bd]))
            else:
                R.M = np.ascontiguousarray(np.hstack([np.zeros((self.n, self.n)), Ainv @ self.Bd]))
        R.U = np.zeros(self.ndev + len(self._S)) if R.Q is not None else None
        R.act = self._gate(seg)
        lo = np.where(seg == 0, -INF, np.where(seg == 1, self.BP[:, 0], self.BP[:, 1]))
        hi = np.where(seg == 0, self.BP[:, 0], np.where(seg == 1, self.BP[:, 1], INF))
        R.lo, R.hi = lo, hi
        R.u = np.zeros(self.n)            # массивы постоянные (на них указывает таблица C), значения — в _u
        R.u_ver = -1
        R.addr = None
        R.seg = seg.copy()
        R.dt = dt
        R.slot = -1
        if len(self._cache) >= self._cache_cap():
            self._evict()
        self._cache[key] = R
        self.regions_built += 1
        if R.Q is not None:
            self._tab_add(R)
        return R

    def _cache_cap(self) -> int:
        """Сколько наборов участков держать: не больше cache_max и не больше ~cache_mb мегабайт."""
        if self._cap is None:
            per = 8 * (self.n * (len(self.s) + 4) + (self.ndev + len(self._S) + self.n) * max(len(self._Tn), 1)
                       + 4 * self.ndev) + 600
            self._cap = max(256, min(self.cache_max, int(self.cache_mb * 1e6 / per)))
        return self._cap

    def _evict(self):
        """Выкинуть четверть давно не использованных наборов (по отметкам времени, которые ставит и C)."""
        items = list(self._cache.items())
        def last(kv):
            R = kv[1]
            return self._tabs[R.dt]["stamp"][R.slot] if R.slot >= 0 else -1
        items.sort(key=last)
        drop = items[:max(1, len(items) // 4)]
        touched = set()
        for key, R in drop:
            del self._cache[key]
            if R.slot >= 0:
                T = self._tabs[R.dt]
                T["regs"][R.slot] = None
                T["free"].append(R.slot)
                R.slot = -1
                touched.add(R.dt)
        self._evicted += len(drop)
        for dt in touched:
            self._rehash(self._tabs[dt])

    def _u(self, R):
        if R.u_ver != self.s_ver:
            np.matmul(R.Ms, self.s, out=R.u)
            R.u += R.m0
            R.u_ver = self.s_ver
            if R.Q is not None:
                nd_ = self.ndev
                np.matmul(self.W[:nd_], R.u, out=R.U[:nd_])
                R.U[:nd_] += self.w0[:nd_]
                R.U[nd_:] = R.u[self._S]
        return R.u

    # ------------------------------------------------------------ рабочая точка
    def dc(self):
        """Рабочая точка: включаем питание и досчитываем без шума, увеличивая шаг (1 мкс … 1 мс).
        Для кусочно-линейной схемы это надёжнее прямого решения по постоянному току."""
        for dt, steps in ((1e-7, 50), (1e-6, 100), (1e-5, 100), (1e-4, 200), (1e-3, 2000), (1e-4, 50), (1e-5, 50)):
            self.run(steps, dt=dt, noise=False, drift=False)
        self.t = 0.0
        return self.x

    def settle(self, t: float, dt: float | None = None):
        """Досчитать t секунд крупным шагом без шума (рабочая точка с учётом ёмкостей)."""
        dt = dt or max(self.dt, 1e-5)
        steps = max(1, int(math.ceil(t / dt)))
        self.run(steps, dt=dt, noise=False)

    # ------------------------------------------------------------ шум
    def _new_batch(self, B, white: bool = True):
        """Пачка шума на B шагов (шаги × приводы). white=False — без белых приводов (их считает C)."""
        nd = max(self.nd, 1)
        out = np.zeros((B, nd))
        dt = self.dt
        t0 = self.step_count
        self._batch_white = white
        wk = self._white_k
        if len(wk) and white:
            # все белые источники одним вызовом (так быстрее, чем по столбцу)
            sig = self._white_sig * math.sqrt(1.0 / (2 * dt))
            out[:, wk] = self.rng.standard_normal((B, len(wk))) * sig
        for k, d in enumerate(self.bld.drives):
            kind = d["kind"]
            if kind == "white":
                continue
            elif kind == "rtn":
                out[:, k] = self._rtn(k, d, B, dt) * d["amp"]
            elif kind == "pink":
                out[:, k] = self._pink(k, d, B, dt)
            elif kind == "sine":
                tt = (t0 + np.arange(B)) * dt
                out[:, k] = d["amp"] * np.sin(2 * math.pi * d["freq"] * tt + d.get("phase", 0.0))
        return out

    def _rtn(self, k, d, B, dt):
        """Телеграфный шум 0/1. Симметричный (rate — частота переключений) или несимметричный:
        t_on/t_off — средние времена в состояниях 1 и 0 (экспоненциальные)."""
        st = self._rtn_state
        if "t_on" not in d:
            p = min(1.0, d["rate"] * dt)
            flips = self.rng.random(B) < p
            x = (np.cumsum(flips) + st[k]) % 2
            st[k] = x[-1] if B else st[k]
            return x
        # несимметричный: храним состояние и остаток времени в нём (в шагах)
        rem = self._rtn_rem.get(k)
        cur = int(st[k])
        if rem is None:
            rem = self.rng.exponential((d["t_on"] if cur else d["t_off"]) / dt)
        x = np.empty(B)
        i = 0
        while i < B:
            n = int(min(B - i, math.ceil(rem))) if rem > 0 else 0
            if n:
                x[i:i + n] = cur
                i += n
                rem -= n
            if rem <= 0:
                cur ^= 1
                rem += self.rng.exponential((d["t_on"] if cur else d["t_off"]) / dt)
        st[k] = cur
        self._rtn_rem[k] = rem
        return x

    def _pink(self, k, d, B, dt):
        """Шум 1/f («фликкер»): сумма процессов Орнштейна–Уленбека с частотами среза через ~октаву
        от f_lo до f_hi. Плотность (одностор.) ≈ density²·f_c/f — равна белой density на частоте f_c."""
        bank = self._pink_bank.get(k)
        if bank is None:
            f_lo, f_hi = d.get("f_lo", 1.0), d.get("f_hi", 1e5)
            n = max(2, int(math.ceil(math.log(f_hi / f_lo) / math.log(2.0))) + 1)
            fs = np.geomspace(f_lo, f_hi, n)
            lam = 2 * math.pi * fs
            r = fs[1] / fs[0]
            # Σ 4σ²λ/(λ²+ω²) по лог-сетке ≈ 4σ²·(π/2)/(ω·ln r) → σ² = A²·ln r/(2π)·(2π)/... подбираем численно
            f_test = math.sqrt(f_lo * f_hi)
            w = 2 * math.pi * f_test
            unit = float(np.sum(4 * lam / (lam ** 2 + w ** 2)))
            A2 = d["density"] ** 2 * d["f_c"]           # S(f) = A2/f
            var = A2 / f_test / unit                    # σ² каждого процесса
            a = np.exp(-lam * dt)
            bank = {"a": a, "b": np.sqrt(var * (1 - a ** 2)), "x": self.rng.standard_normal(n) * math.sqrt(var)}
            self._pink_bank[k] = bank
        a, b, x = bank["a"], bank["b"], bank["x"]
        out = np.zeros(B)
        if "CH" not in bank:
            lam_dt = float(-np.log(a).max())
            CH = max(1, min(512, int(6.0 / max(lam_dt, 1e-12))))   # кусками: a^±n не теряют точность
            j = np.arange(CH)[:, None]
            bank.update(CH=CH, pw1=a[None, :] ** (j + 1), pj=a[None, :] ** j, pinv=b[None, :] / a[None, :] ** j)
        CH, pw1, pj, pinv = bank["CH"], bank["pw1"], bank["pj"], bank["pinv"]
        for s0 in range(0, B, CH):
            m = min(CH, B - s0)
            xi = self.rng.standard_normal((m, len(a)))
            # x_j = a^(j+1)·x0 + Σ_{i≤j} a^(j−i)·b·ξ_i
            seq = pw1[:m] * x[None, :] + np.cumsum(xi * pinv[:m], axis=0) * pj[:m]
            out[s0:s0 + m] = seq.sum(axis=1)
            x = seq[-1].copy()
        bank["x"] = x
        # шум задан как напряжение/ток в единицах density → сразу ток
        return out

    # ------------------------------------------------------------ переходный процесс
    # ------------------------------------------------------------ дрейф источников
    def add_drift(self, name: str, sigma: float, tau: float, tc: float = 0.0):
        """Медленный дрейф источника name: процесс Орнштейна–Уленбека (σ, В; τ, с) вокруг номинала.
        Обновляется раз в DRIFT_STEP модельного времени (сам по себе медленный)."""
        k = self.src_index.get(name)
        if k is None or (not sigma and not tc):
            return
        self.slow.append({"k": k, "nom": float(self.s[k]), "sigma": float(sigma), "tau": max(float(tau), 1e-3),
                          "x": float(self.rng.standard_normal() * sigma), "t": 0.0})
        self.s[k] = self.slow[-1]["nom"] + self.slow[-1]["x"]
        self.s_ver += 1

    def _drift_step(self, h: float):
        for d in self.slow:
            a = math.exp(-h / d["tau"])
            d["x"] = d["x"] * a + d["sigma"] * math.sqrt(1 - a * a) * float(self.rng.standard_normal())
            self.s[d["k"]] = d["nom"] + d["x"]
        if self.slow:
            self.s_ver += 1

    DRIFT_STEP = 0.02      # дрейф медленный (секунды–минуты): обновлять раз в 20 мс модельного времени

    def run(self, steps: int, rec=None, rec_all: bool = False, dt: float | None = None, noise: bool = True,
            every: int = 1, drift: bool = True):
        """Как _run, но с медленным дрейфом источников (если есть): отрезками по DRIFT_STEP."""
        dt_run = self.dt if dt is None else dt
        if not self.slow or not drift or steps * dt_run <= self.DRIFT_STEP:
            if self.slow and drift:
                self._drift_acc = getattr(self, "_drift_acc", 0.0) + steps * dt_run
                if self._drift_acc >= self.DRIFT_STEP:
                    self._drift_step(self._drift_acc)
                    self._drift_acc = 0.0
            return self._run(steps, rec, rec_all, dt, noise, every)
        chunk = max(every, int(self.DRIFT_STEP / dt_run) // every * every)
        parts = []
        done = 0
        while done < steps:
            m = min(chunk, steps - done)
            r = self._run(m, rec, rec_all, dt, noise, every)
            if r is not None:
                parts.append(r)
            done += m
            self._drift_step(m * dt_run)
        return np.concatenate(parts) if parts else None

    def _run(self, steps: int, rec=None, rec_all: bool = False, dt: float | None = None, noise: bool = True,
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
        if lib is None and batch is not None and not self._batch_white:
            batch = None                     # пачка без белого шума (его считал C) — здесь нужна полная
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

    # ------------------------------------------------------------ таблица наборов для C
    # Для каждого шага dt — таблица: ключи (участки всех приборов), указатели на матрицы набора, версия
    # источников, при которой посчитан u (C пересчитывает сам), отметка последнего использования (для
    # вытеснения) и хэш-таблица ключ → номер. Номера (слоты) постоянны, освободившиеся занимают новые наборы.
    PTR = ("Q", "U", "G", "u", "lo", "hi", "act", "Ms", "m0")

    def _tab_new(self, dt):
        cap = 64
        T = {"dt": dt, "keys": np.zeros((cap, max(self.ndev, 1)), np.int8),
             "ptr": np.zeros((len(self.PTR), cap), np.uintp), "ver": np.full(cap, -1, np.int64),
             "stamp": np.zeros(cap, np.int64), "h": np.zeros(cap, np.uint32),
             "hash": np.full(4 * cap, -1, np.int32), "n": 0, "regs": [], "free": []}
        self._tabs[dt] = T
        return T

    def _tab_add(self, R):
        T = self._tabs.get(R.dt) or self._tab_new(R.dt)
        if T["free"]:
            i = T["free"].pop()
            T["regs"][i] = R
        else:
            i = T["n"]
            if i >= len(T["ver"]):
                c2 = 2 * len(T["ver"])
                for name, fill in (("keys", 0), ("ver", -1), ("stamp", 0), ("h", 0)):
                    a = T[name]
                    b = np.full((c2,) + a.shape[1:], fill, a.dtype)
                    b[:i] = a[:i]
                    T[name] = b
                p = np.zeros((len(self.PTR), c2), np.uintp)
                p[:, :i] = T["ptr"][:, :i]
                T["ptr"] = p
                T["hash"] = np.full(4 * c2, -1, np.int32)
                self._rehash(T)
            T["regs"].append(R)
            T["n"] = i + 1
        R.slot = i
        T["keys"][i, :len(R.seg)] = R.seg
        for r, name in enumerate(self.PTR):
            T["ptr"][r, i] = getattr(R, name).ctypes.data
        T["ver"][i] = -1                    # u ещё не считан: C посчитает при первом заходе
        T["stamp"][i] = self._tick
        T["h"][i] = _seg_hash(R.seg)
        _hash_put(T, i)

    @staticmethod
    def _rehash(T):
        T["hash"][:] = -1
        for i, R in enumerate(T["regs"]):
            if R is not None:
                _hash_put(T, i)

    def _ct(self, dt):
        """Ёмкостная часть правой части для шага dt (разреженно, в координатах Tn × S)."""
        v = self._CT_dt.get(dt)
        if v is None:
            v = self._CT_dt[dt] = np.ascontiguousarray(self._CT[2] / dt)
        return v

    def _run_fast(self, lib, R, u, x, steps, rec, out, every, use_noise, batch, bi, dt_run):
        """Цикл на C: C делает шаги и сам переключает уже известные наборы участков; новые наборы
        (и устаревшие после смены источников) достраивает Python."""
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
        import ctypes
        rb3 = getattr(lib, "run_block3", None) if (dt_run and len(self._Tn) and R.Q is not None) else None
        if rb3 is not None:
            S, ns, nt = self._S, len(self._S), len(self._Tn)
            ctr, ctc, _ = self._CT
            ctv = self._ct(dt_run)
            btr, btc, btv = self._BT
            rhs = np.zeros(nt)
            rhs_last = np.zeros(nt)
            q = np.zeros(ndev + ns)
            xs = np.zeros(max(ns, 1))
            red = (ns, nt, S.ctypes.data, len(ctv), ctr.ctypes.data, ctc.ctypes.data, ctv.ctypes.data,
                   len(btv), btr.ctypes.data, btc.ctypes.data, btv.ctypes.data)
            bufs = (rhs.ctypes.data, rhs_last.ctypes.data, q.ctypes.data, xs.ctypes.data)
            wk32 = np.ascontiguousarray(self._white_k, np.int32)
            wsig = np.ascontiguousarray(self._white_sig * math.sqrt(1.0 / (2 * self.dt)))
            pending = ctypes.c_int(0)
            wargs = (len(wk32), wk32.ctypes.data, wsig.ctypes.data, self._xo.ctypes.data, self._eta.ctypes.data,
                     ctypes.byref(pending))
            if use_noise and batch is not None and self._batch_white:
                batch = None                 # пачка с белым шумом — от другого способа счёта; новая без него
        elif use_noise and batch is not None and not self._batch_white:
            batch = None
        run_block = lib.run_block
        cur = ctypes.c_int(0)
        Ra = self._addr(R, u) if rb3 is None else None
        while k < steps:
            if use_noise:
                if batch is None or bi >= len(batch):
                    batch = self._new_batch(self.batch_len, white=rb3 is None)
                    bi = 0
                m = min(steps - k, len(batch) - bi)
                nzp = batch.ctypes.data + bi * nd * 8
            else:
                m, nzp = steps - k, None
            if rb3 is not None:
                T = self._tabs[dt_run]
                cur.value = R.slot
                pp = T["ptr"]
                done = rb3(n, nd, ndev, *red, xp, nzp, m, recp, nrec, outp, every, k, *bufs,
                           1 if tries >= 16 else 0, bpp, segp, T["keys"].ctypes.data,
                           *(pp[r].ctypes.data for r in range(len(self.PTR))), ctypes.byref(cur),
                           Wp, w0p, len(self.s), self.s.ctypes.data, self.s_ver,
                           T["ver"].ctypes.data, T["hash"].ctypes.data, len(T["hash"]) - 1,
                           T["stamp"].ctypes.data, self._tick, *wargs)
                R = T["regs"][cur.value]
                self._tick += done
            else:
                done = run_block(n, nd, ndev, Ra[0], Ra[1], Wp, w0p, Ra[2], Ra[3], xp, nzp, Ra[4], m, recp, nrec,
                                 outp, every, k, zp, xnp, yp, 1 if tries >= 16 else 0, bpp, segp)
            k += done
            if use_noise:
                bi += done
            if done == m:
                tries = 0
                continue
            # прибор сменил участок на новый: новые матрицы и тот же шаг заново
            tries = tries + 1 if done == 0 else 1
            R = cache.get((dt_run, segbuf.tobytes()))
            if R is None:
                R = self._region(segbuf.copy(), dt_run)
            u = self._u(R)
            if rb3 is None:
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

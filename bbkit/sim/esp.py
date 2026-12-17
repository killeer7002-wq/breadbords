"""Виртуальная ESP32 с измерительной прошивкой bench (firmware/src/bench/main.cpp) поверх симуляции схемы.

Понимает те же текстовые команды и отвечает теми же строками, что настоящая прошивка:

    set <a> <b> · filt <ns> · meas <N> <dt_ns> · cap <N> <dt_ns> · pc <ms> · vd 1 <n> · ver · ping

Номера выводов (ЦАП A/B, выходы A/B) — параметры ESP32 fw_dac_a, fw_dac_b, fw_out_a, fw_out_b
(по умолчанию 25, 26, 34, 35). Можно взять их из заголовка своей прошивки: pins_header=путь к .h
с константами PIN_DAC_A/PIN_DAC_B/PIN_OUT_A/PIN_OUT_B. Симуляция не зависит от других проектов.

Время. Схема живёт в виртуальном времени. Команда meas/cap/pc занимает ровно столько виртуального
времени, сколько заняла бы на стенде. Паузы между командами (time.sleep в программе на компьютере,
расчёты) по умолчанию берутся по настенным часам, но не длиннее idle_max_ms, и досчитываются крупным
шагом без шума: так фильтр порога (R13·C5) успевает установиться после set, как на стенде.
"""
from __future__ import annotations

import collections
import math
import re
import threading
import time
from pathlib import Path

import numpy as np

from .circuit import Circuit, ESP32, digitize

FW_VERSION = "bench 2 sim"
DEFAULT_PINS = {"dac_a": 25, "dac_b": 26, "out_a": 34, "out_b": 35}


def read_pins(path, pins: dict | None = None) -> dict:
    """Распиновка из заголовка прошивки (PIN_DAC_A = 25 …). Чего нет в файле — остаётся из pins."""
    pins = dict(pins or DEFAULT_PINS)
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8")
    except OSError:
        return pins
    for key, name in (("dac_a", "PIN_DAC_A"), ("dac_b", "PIN_DAC_B"), ("out_a", "PIN_OUT_A"), ("out_b", "PIN_OUT_B")):
        m = re.search(rf"\b{name}\b\s*(?:=\s*)?\(?\s*(\d+)", text)
        if m:
            pins[key] = int(m.group(1))
    return pins


class FirmwareError(RuntimeError):
    pass


class VirtualESP32:
    """Прошивка bench на виртуальной ESP32. handle(line) → список строк ответа."""

    CHUNK = 400_000      # шагов за раз при длинных записях (ограничивает память)

    def __init__(self, circuit: Circuit, esp_key: str | None = None, pins: dict | None = None,
                 idle: str | float = "wall", log_len: int = 500, pins_header: str | None = None):
        self.c = circuit
        if esp_key:
            self.esp: ESP32 | None = circuit.esp(esp_key)
            if self.esp is None:
                raise FirmwareError(f"нет ESP32 «{esp_key}»; есть: {', '.join(e.key for e in circuit.esps()) or 'никакой'}")
        else:
            # несколько ESP32 (лишние экземпляры, запасные платы) — берём ту, у которой выводы прошивки
            # действительно подключены к схеме
            cands = circuit.esps()
            if not cands:
                raise FirmwareError("в схеме нет ESP32 (деталь esp32 или модуль esp32_devkit_*)")

            def fw_pins(e):
                q = {k: int(e.params.get(f"fw_{k}", v)) for k, v in DEFAULT_PINS.items()}
                if pins_header:
                    q = read_pins(pins_header, q)
                q = pins or q
                return [f"IO{q[k]}" for k in ("dac_a", "dac_b", "out_a", "out_b")]
            self.esp = max(cands, key=lambda e: circuit.esp_score(e, fw_pins(e)))
            if len(cands) > 1:
                w = (f"в схеме {len(cands)} ESP32, прошивка работает на {self.esp.key}; остальные "
                     f"({', '.join(e.key for e in cands if e is not self.esp)}) — лишние?")
                if w not in circuit.warnings:
                    circuit.warnings.append(w)
        self.p = self.esp.params
        base = {k: int(self.p.get(f"fw_{k}", v)) for k, v in DEFAULT_PINS.items()}
        if pins_header:
            base = read_pins(pins_header, base)
        self.pins = pins or base
        pn = self.esp.pin_net
        self.dac_pin = {"a": f"IO{self.pins['dac_a']}", "b": f"IO{self.pins['dac_b']}"}
        self.out_pin = {"a": f"IO{self.pins['out_a']}", "b": f"IO{self.pins['out_b']}"}
        for ch, pin in list(self.dac_pin.items()) + list(self.out_pin.items()):
            if pin not in pn:
                raise FirmwareError(f"у ESP32 {self.esp.key} нет вывода {pin} (номера выводов прошивки — "
                                    "параметры fw_* у ESP32 на вкладке «Параметры»)")
        eng = circuit.engine
        self.gnd = eng.node_index(self.esp.gnd_net)
        self.out_idx = [eng.node_index(pn[self.out_pin["a"]]), eng.node_index(pn[self.out_pin["b"]])]
        self.dac_idx = [eng.node_index(pn[self.dac_pin["a"]]), eng.node_index(pn[self.dac_pin["b"]])]
        self.codes = [128, 128]
        self.glitch_ns = 0
        self.dig_state = [0, 0]
        self.idle = idle
        self._last = time.monotonic()
        self.lock = threading.RLock()
        self.log = collections.deque(maxlen=log_len)
        self.counters = {"commands": 0, "virtual_s": 0.0, "cpu_s": 0.0}
        self.last_window = None       # последняя запись выходов (для графиков в редакторе)
        self.capmax = int(self.p.get("capmax", 440000))
        self._apply_dac()
        if not getattr(circuit, "_dc_done", False):
            circuit.dc()
            circuit._dc_done = True
        self.ready_line = f"READY pbit-{FW_VERSION} capmax={self.capmax}"

    # ------------------------------------------------------------ железо
    def _apply_dac(self):
        for i, ch in enumerate("ab"):
            pin = self.dac_pin[ch]
            self.c.engine.set_source(f"{self.esp.key}:{pin}", self.esp.dac_volts(pin, self.codes[i]))

    def _v(self, V, k):
        i = self.out_idx[k]
        v = V[:, k] if V.ndim == 2 else V
        return v

    def _advance_idle(self):
        """Пауза между командами. Настоящая схема всё это время шумит, поэтому последние idle_noise_ms паузы
        считаются мелким шагом с шумом (успевают установиться порог после set и фильтры), а более ранняя
        часть паузы пропускается: схема в ней стационарна, меняются только медленные дрейфы.
        idle_noise_ms = 0 — старый способ: вся пауза крупным шагом без шума (быстрее, но после неё
        разделительные конденсаторы усилителей «забывают» шумовое смещение)."""
        eng = self.c.engine
        if self.idle == "wall":
            gap = time.monotonic() - self._last
        else:
            gap = float(self.idle) / 1000
        gap = min(gap, self.c.proj["idle_max_ms"] / 1000)
        if gap <= 0:
            return
        noisy = self.c.proj.get("idle_noise_ms", 0) / 1000
        if noisy > 0:
            fine = min(gap, noisy)
            steps = max(1, int(fine / eng.dt))
            skipped = max(gap - steps * eng.dt, 0.0)
            if skipped:
                eng.t += skipped
                if eng.slow:
                    eng._drift_step(skipped)
            eng.run(steps)
            self.counters["virtual_s"] += gap
            return
        idt = self.c.proj["idle_dt_us"] * 1e-6
        steps = int(gap / idt)
        if steps:
            eng.run(steps, dt=idt, noise=False)
            self.counters["virtual_s"] += steps * idt
        # шум снова «разогреть» мелким шагом: полоса усилителей ~100 кГц, 50 мкс хватает
        eng.run(int(50e-6 / eng.dt) + 1)

    def _record_outputs(self, T: float):
        """Досчитать T секунд мелким шагом, вернуть логические уровни выходов на каждом шаге (2 × шаги)."""
        eng = self.c.engine
        steps = max(1, int(math.ceil(T / eng.dt)))
        rec = [i for i in self.out_idx] + ([self.gnd] if self.gnd >= 0 else [])
        out = []
        left = steps
        while left > 0:
            k = min(left, self.CHUNK)
            V = eng.run(k, rec=rec)
            g = V[:, 2] if self.gnd >= 0 else 0.0
            for j in range(2):
                v = V[:, j] - g
                d = self.esp.digital(v, init=self.dig_state[j], rng=eng.rng)
                self.dig_state[j] = int(d[-1])
                out.append((j, d))
            left -= k
        self.counters["virtual_s"] += steps * eng.dt
        A = np.concatenate([d for j, d in out if j == 0])
        B = np.concatenate([d for j, d in out if j == 1])
        self._keep_window(A, B)
        return A, B

    def _keep_window(self, A, B, n=4000):
        dt = self.c.engine.dt
        k = min(len(A), n)
        self.last_window = {"dt": dt, "t_end": self.c.engine.t, "a": A[-k:].tolist(), "b": B[-k:].tolist()}

    def _samples(self, A, B, N, dt_s):
        eng_dt = self.c.engine.dt
        idx = np.minimum(((np.arange(N) + 1) * dt_s / eng_dt).astype(np.int64) - 1, len(A) - 1)
        idx = np.maximum(idx, 0)
        return A[idx], B[idx]

    def _edges(self, d):
        """Фронты и спады, которые насчитал бы PCNT (с фильтром коротких импульсов)."""
        if len(d) < 2:
            return 0
        if self.glitch_ns:
            k = max(1, int(round(self.glitch_ns * 1e-9 / self.c.engine.dt)))
            d = _deglitch(d, k)
        n = int(np.count_nonzero(np.diff(d.astype(np.int8))))
        pb = self.p.get("pcnt_bounce_pct", 0)
        if pb > 0 and n and self.glitch_ns < self.p.get("pcnt_bounce_ns", 20):
            # дребезг короче шага модели: PCNT видит лишнюю пару фронтов на части переходов
            n += 2 * int(self.c.engine.rng.binomial(n, min(pb / 200, 0.5)))
        return n

    # ------------------------------------------------------------ команды
    def handle(self, line: str) -> list[str]:
        line = line.strip()
        if not line:
            return []
        with self.lock:
            t0 = time.perf_counter()
            try:
                if line not in ("ping", "ver"):
                    self._advance_idle()
                resp = self._dispatch(line)
            except Exception as e:      # прошивка не падает от плохой команды
                resp = [f"ERR {line} ({type(e).__name__}: {e})"]
            dt = time.perf_counter() - t0
            self.counters["commands"] += 1
            self.counters["cpu_s"] += dt
            head = resp[0] if resp else ""
            self.log.append({"t": round(self.c.engine.t, 6), "cmd": line, "resp": head[:200],
                             "lines": len(resp), "cpu_ms": round(dt * 1000, 1)})
            self._last = time.monotonic()
            return resp

    def _dispatch(self, line: str) -> list[str]:
        w = line.split()
        cmd = w[0]
        nums = []
        for x in w[1:]:
            try:
                nums.append(int(x))
            except ValueError:
                return [f"ERR {line}"]
        if cmd == "set" and len(nums) == 2:
            self.codes = [min(max(nums[0], 0), 255), min(max(nums[1], 0), 255)]
            self._apply_dac()
            return [f"OK set {self.codes[0]} {self.codes[1]}"]
        if cmd == "filt" and len(nums) == 1:
            if nums[0] > 12787:
                return [f"ERR {line}"]
            self.glitch_ns = nums[0]
            return [f"OK filt {self.glitch_ns}"]
        if cmd == "meas" and len(nums) == 2:
            return [self._meas(*nums)]
        if cmd == "cap" and len(nums) == 2:
            return self._cap(*nums)
        if cmd == "pc" and len(nums) == 1:
            A, B = self._record_outputs(nums[0] / 1000)
            return [f"PC ms={nums[0]} e1={self._edges(A)} e2={self._edges(B)} glitch={self.glitch_ns}"]
        if cmd == "vd" and len(nums) == 2:
            return [self._vd(max(nums[1], 1))]
        if cmd == "ver":
            return [f"VER {FW_VERSION}"]
        if cmd == "ping":
            return ["PONG"]
        return [f"ERR {line}"]

    def _period(self, dt_ns, cap=False):
        """Шаг опроса как у прошивки: без ожидания — время тела цикла, с ожиданием — не меньше тела
        цикла с ожиданием (у настоящей ESP32 они разные, см. loop_wait_ns, cap_loop_ns, cap_wait_ns)."""
        p = self.p
        loop = p["loop_ns"]
        if cap:
            loop = p.get("cap_loop_ns") or loop
            body = (p.get("cap_wait_ns") or loop) if dt_ns > 0 else loop
        else:
            body = (p.get("loop_wait_ns") or loop) if dt_ns > 0 else loop
        return max(dt_ns, body) * 1e-9

    def _late(self, N, dt_ns, dt_s):
        """Счётчик late прошивки: шаг опоздал больше чем на половину dt (тело цикла длиннее dt)."""
        if dt_ns <= 0 or N < 2:
            return 0
        return N - 1 if dt_s * 1e9 - dt_ns > dt_ns / 2 else 0

    def _meas(self, N, dt_ns):
        N = max(int(N), 0)
        dt_s = self._period(dt_ns)
        A, B = self._record_outputs(N * dt_s)
        a, b = self._samples(A, B, N, dt_s)
        n1, n2, n11 = int(a.sum()), int(b.sum()), int((a & b).sum())
        f1 = int(np.count_nonzero(np.diff(a.astype(np.int8)))) if N > 1 else 0
        f2 = int(np.count_nonzero(np.diff(b.astype(np.int8)))) if N > 1 else 0
        cyc = int(N * dt_s * 240e6)
        return (f"MEAS a={self.codes[0]} b={self.codes[1]} N={N} dt_ns={dt_ns} n1={n1} n2={n2} n11={n11} "
                f"f1={f1} f2={f2} e1={self._edges(A)} e2={self._edges(B)} cyc={cyc} late={self._late(N, dt_ns, dt_s)} glitch={self.glitch_ns}")

    def _cap(self, N, dt_ns):
        N = min(max(int(N), 0), self.capmax)
        if N == 0:
            return ["ERR nobuf"]
        dt_s = self._period(dt_ns, cap=True)
        A, B = self._record_outputs(N * dt_s)
        a, b = self._samples(A, B, N, dt_s)
        s = (a | (b << 1)).astype(np.uint8)
        pad = (-len(s)) % 4
        s = np.concatenate([s, np.zeros(pad, np.uint8)]).reshape(-1, 4)
        packed = (s[:, 0] | (s[:, 1] << 2) | (s[:, 2] << 4) | (s[:, 3] << 6)).astype(np.uint8)
        hexs = packed.tobytes().hex()
        lines = [f"CAP a={self.codes[0]} b={self.codes[1]} N={N} dt_ns={dt_ns} cyc={int(N * dt_s * 240e6)} late={self._late(N, dt_ns, dt_s)} "
                 f"e1={self._edges(A)} e2={self._edges(B)} glitch={self.glitch_ns}"]
        lines += [hexs[i:i + 128] for i in range(0, len(hexs), 128)]
        lines.append("END")
        return lines

    def _vd(self, n):
        eng = self.c.engine
        # каждое чтение АЦП2 ≈ 20 мкс, два вывода по очереди; дольше 5 мс не считаем
        t = min(2 * n * 20e-6, 5e-3)
        steps = max(1, int(t / eng.dt))
        rec = self.dac_idx + ([self.gnd] if self.gnd >= 0 else [])
        V = eng.run(steps, rec=rec)
        self.counters["virtual_s"] += steps * eng.dt
        g = V[:, 2] if self.gnd >= 0 else 0.0
        out = []
        p = self.p
        rng = eng.rng
        for j in range(2):
            v = float(np.mean(V[:, j] - g)) * 1000
            v = v * p["adc_gain"] + p["adc_offset_mv"] + self.esp.adc_error_mv(v) \
                + rng.normal(0, p["adc_noise_mv"] / math.sqrt(n))
            out.append(max(0, int(round(100 * v))))
        return f"VD a={self.codes[0]} b={self.codes[1]} mvA_x100={out[0]} mvB_x100={out[1]} n={n}"

    def status(self) -> dict:
        return {"codes": self.codes, "glitch_ns": self.glitch_ns, "t_virtual": self.c.engine.t,
                "pins": {"dac": self.dac_pin, "out": self.out_pin}, "counters": dict(self.counters),
                "log": list(self.log)[-50:]}


def _deglitch(d, k):
    """Убрать импульсы короче k шагов (как фильтр PCNT): короткий участок принимает прежний уровень."""
    if k <= 1 or len(d) < 2:
        return d
    d = d.copy()
    change = np.flatnonzero(np.diff(d.astype(np.int8))) + 1
    starts = np.concatenate([[0], change])
    ends = np.concatenate([change, [len(d)]])
    for s, e in zip(starts[1:], ends[1:]):
        if e - s < k and e != len(d):
            d[s:e] = d[s - 1]
    return d


class SimBench:
    """То же, что pbit.hw.bench.Bench (set, filt, meas, cap, pc, version, _cmd, _kv), но без порта:
    команды идут прямо в VirtualESP32. Удобно для тестов и скриптов."""

    def __init__(self, vesp: VirtualESP32):
        self.v = vesp
        self.fw_version = self.version()

    def _cmd(self, line, key, timeout=30.0):
        for l in self.v.handle(line):
            if l.startswith(key):
                return l
            if l.startswith("ERR"):
                raise RuntimeError(l)
        raise TimeoutError(line)

    @staticmethod
    def _kv(line):
        d = {}
        for tok in line.split()[1:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                d[k] = int(v)
        return d

    def set(self, a, b, settle=0.03):
        self._cmd(f"set {int(a)} {int(b)}", "OK set")
        if self.v.idle == "wall":
            time.sleep(settle)

    def filt(self, ns):
        self._cmd(f"filt {int(ns)}", "OK filt")

    def meas(self, N, dt_ns):
        return self._kv(self._cmd(f"meas {int(N)} {int(dt_ns)}", "MEAS"))

    def pc(self, ms):
        return self._kv(self._cmd(f"pc {int(ms)}", "PC"))

    def cap(self, N, dt_ns):
        lines = self.v.handle(f"cap {int(N)} {int(dt_ns)}")
        if not lines or not lines[0].startswith("CAP"):
            raise RuntimeError(lines[0] if lines else "нет ответа")
        hdr = self._kv(lines[0])
        raw = np.frombuffer(bytes.fromhex("".join(lines[1:-1])), dtype=np.uint8)
        s = np.stack([(raw >> (2 * k)) & 3 for k in range(4)], axis=1).reshape(-1)[: hdr["N"]]
        hdr["a_bits"] = (s & 1).astype(np.uint8)
        hdr["b_bits"] = ((s >> 1) & 1).astype(np.uint8)
        return hdr

    def version(self):
        return self._cmd("ver", "VER")[4:].strip()

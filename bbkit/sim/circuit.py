"""Схема для симуляции: детали с параметрами → кирпичи движка (engine.Builder) и «щупы» для графиков.

Вход — плоский список деталей (его готовит adapt.py из файла макеток/схемы):

    {"key": "P1/R1", "inst": "P1", "id": "R1", "kind": "resistor", "model": "", "value": "100к",
     "preset": "", "pins": [["1", "N003"], ["2", "N004"]], "sim": {...}}

Имена цепей — как в нетлисте редактора, земля — «0».
"""
from __future__ import annotations

import hashlib
import math

import numpy as np

from . import models as MD
from .engine import Builder, Engine, K_BOLTZ, INF

G_OFF = 1e-9      # проводимость закрытого перехода
G_CLAMP = 1.0     # жёсткость ограничения выхода ОУ, См
RP_OPAMP = 1e6    # сопротивление внутреннего узла ОУ


class SimError(ValueError):
    pass


def _pins(part) -> list[tuple[str, str]]:
    p = part.get("pins") or []
    if isinstance(p, dict):
        return [(k, v) for k, v in p.items()]
    return [(str(a), str(b)) for a, b in p]


class Element:
    kind = ""
    title = ""

    def __init__(self, part: dict, params: dict):
        self.part = part
        self.key = part["key"]
        self.params = params
        self.pins = _pins(part)
        self.pin_net = dict(self.pins)
        self.notes: list[str] = []

    def build(self, b: Builder, ctx: dict):
        pass

    def post_engine(self, eng: Engine, ctx: dict):
        """После сборки движка: медленные дрейфы источников и т. п."""
        pass

    # щупы: [(id, подпись, единица, функция(V) -> массив)]
    def probes(self, ctx) -> list:
        return [(f"V({n})", f"{n}: {net}", "В", _vnet(ctx, net)) for n, net in self.pins]

    def info(self) -> dict:
        return {"key": self.key, "kind": self.kind, "params": self.params,
                "pins": self.pins, "notes": self.notes}


def _vnet(ctx, net):
    i = ctx["node"](net)
    if i < 0:
        return lambda V: np.zeros(len(V), np.float32)
    return lambda V: V[:, i]


def _vdiff(ctx, a, b):
    fa, fb = _vnet(ctx, a), _vnet(ctx, b)
    return lambda V: fa(V) - fb(V)


def _ddt(arr, dt):
    d = np.empty_like(arr)
    d[1:] = np.diff(arr) / dt
    d[0] = d[1] if len(arr) > 1 else 0.0
    return d


# ------------------------------------------------------------------ пассивные

class Resistor(Element):
    kind = "resistor"

    def build(self, b, ctx):
        (_, na), (_, nb) = self.pins[:2]
        R = max(float(self.params["R"]), 1e-6)
        dT = ctx["proj"]["temp_c"] - 25.0
        if self.params.get("tc_ppm") and dT:
            R *= 1 + self.params["tc_ppm"] * 1e-6 * dT
        self.R_eff = R
        a, c = b.node(na), b.node(nb)
        b.conductance(a, c, 1.0 / R)
        if self.params.get("noise", True) and ctx["proj"]["thermal_noise"]:
            dens = math.sqrt(4 * K_BOLTZ * (ctx["proj"]["temp_c"] + 273.15) / R)
            b.drive(a, c, "white", density=dens)

    def probes(self, ctx):
        (_, na), (_, nb) = self.pins[:2]
        R = float(self.params["R"])
        v = _vdiff(ctx, na, nb)
        return [("V", f"U на {self.part['id']}", "В", v),
                ("I", f"I через {self.part['id']}", "А", lambda V: v(V) / R),
                ("P", "мощность", "Вт", lambda V: v(V) ** 2 / R)]


class Capacitor(Element):
    kind = "capacitor"

    def build(self, b, ctx):
        (_, na), (_, nb) = self.pins[:2]
        a, c = b.node(na), b.node(nb)
        C = float(self.params["C"])
        dT = ctx["proj"]["temp_c"] - 25.0
        if self.params.get("tc_pct_per_c") and dT:
            C *= max(0.05, 1 + self.params["tc_pct_per_c"] / 100 * dT)
        b.capacitor(a, c, C)
        if self.params.get("leak_mohm"):
            b.conductance(a, c, 1.0 / (self.params["leak_mohm"] * 1e6))

    def probes(self, ctx):
        (_, na), (_, nb) = self.pins[:2]
        C = float(self.params["C"])
        v = _vdiff(ctx, na, nb)
        dt = ctx["dt_rec"]
        return [("V", f"U на {self.part['id']}", "В", v),
                ("I", f"I через {self.part['id']}", "А", lambda V: C * _ddt(v(V), dt()))]


class Pot(Element):
    kind = "pot"

    def build(self, b, ctx):
        nets = [n for _, n in self.pins]
        if len(nets) < 3:
            return
        R, pos = float(self.params["R"]), min(max(float(self.params["pos"]), 0.0), 1.0)
        n1, nw, n2 = (b.node(x) for x in nets[:3])
        b.conductance(n1, nw, 1.0 / max(R * pos, 1e-3))
        b.conductance(nw, n2, 1.0 / max(R * (1 - pos), 1e-3))


# ------------------------------------------------------------------ полупроводники

def _junction(b: Builder, an: int, kn: int, vf, ron, bv, rz, name, on_extra=None, gate_noise=None):
    """Кусочно-линейный p-n переход: пробой (y<−bv), закрыт, открыт (y>vf); y = v(an) − v(kn).
    on_extra(stamp, g) — добавки на открытом участке (перенос тока в транзисторе)."""
    from .engine import Stamp
    s_br, s_off, s_on = Stamp(), Stamp(), Stamp()
    g_br = 1.0 / rz
    s_br.current(an, kn, {an: g_br, kn: -g_br}, g_br * bv)        # I = (y + bv)/rz
    s_off.conductance(an, kn, G_OFF)
    g_on = 1.0 / ron
    s_on.current(an, kn, {an: g_on, kn: -g_on}, -g_on * vf)       # I = (y − vf)/ron
    if on_extra:
        on_extra(s_on)
    return b.device({an: 1.0, kn: -1.0}, 0.0, (-bv, vf), [s_br, s_off, s_on], name)


class Diode(Element):
    kind = "diode"

    def build(self, b, ctx):
        (_, na), (_, nk) = self.pins[:2]
        p = self.params
        a, k = b.node(na), b.node(nk)
        self.dev = _junction(b, a, k, p["vf"], p["ron"], p["bv"], p["rz"], self.key)
        if p.get("noise_uV"):
            b.drive(a, k, "white", gate=(self.dev, {0}), density=p["noise_uV"] * 1e-6 / p["rz"])

    def probes(self, ctx):
        (_, na), (_, nk) = self.pins[:2]
        p = self.params
        v = _vdiff(ctx, na, nk)

        def cur(V):
            y = v(V)
            return np.where(y > p["vf"], (y - p["vf"]) / p["ron"],
                            np.where(y < -p["bv"], (y + p["bv"]) / p["rz"], y * G_OFF))
        return [("V", "U анод–катод", "В", v), ("I", "ток", "А", cur)]


class Transistor(Element):
    kind = "transistor"

    def build(self, b, ctx):
        pn = {k.upper(): v for k, v in self.pins}
        if not all(x in pn for x in "CBE"):
            raise SimError(f"{self.key}: у транзистора нужны ножки C, B, E")
        p = self.params
        C, B, E = b.node(pn["C"]), b.node(pn["B"]), b.node(pn["E"])
        npn = str(p.get("type", "npn")).lower() != "pnp"
        beta, beta_r, vbe, re = p["beta"], p["beta_r"], p["vbe"], p["re"]
        # «анод» и «катод» переходов и направление переноса тока
        be_a, be_k = (B, E) if npn else (E, B)
        bc_a, bc_k = (B, C) if npn else (C, B)
        tf_from, tf_to = (C, E) if npn else (E, C)
        g = 1.0 / re

        def fwd(st):    # перенос Iк = (Uбэ − vbe)/re из C в E (npn)
            st.current(tf_from, tf_to, {be_a: g, be_k: -g}, -g * vbe)

        def rev(st):
            st.current(tf_to, tf_from, {bc_a: g, bc_k: -g}, -g * vbe)

        bv_ebo = p["bv_ebo"] + p.get("tc_bv_mv", 0) / 1000 * (ctx["proj"]["temp_c"] - 25.0)
        self.bv_eff = bv_ebo
        self.dev_be = _junction(b, be_a, be_k, vbe, re * beta, bv_ebo, p["rz_eb"], self.key + ":BE", fwd)
        self.dev_bc = _junction(b, bc_a, bc_k, vbe, re * beta_r, p["bv_cbo"], 100.0, self.key + ":BC", rev)
        if p.get("noise_uV"):
            b.drive(be_a, be_k, "white", gate=(self.dev_be, {0}), density=p["noise_uV"] * 1e-6 / p["rz_eb"])
        if p.get("noise_uV") and p.get("flicker_fc_khz"):
            fc = p["flicker_fc_khz"] * 1e3
            b.drive(be_a, be_k, "pink", gate=(self.dev_be, {0}), density=p["noise_uV"] * 1e-6 / p["rz_eb"],
                    f_c=fc, f_lo=max(p.get("flicker_flo_hz", 1.0), 1e-3), f_hi=max(10 * fc, 2 * p.get("flicker_flo_hz", 1.0)))
        if p.get("rtn_uA"):
            # ток микроплазмы течёт через переход в сторону пробоя (из катода в анод)
            kw = dict(amp=p["rtn_uA"] * 1e-6, rate=p["rtn_rate_khz"] * 1e3)
            if p.get("rtn_on_us") and p.get("rtn_off_us"):
                kw.update(t_on=p["rtn_on_us"] * 1e-6, t_off=p["rtn_off_us"] * 1e-6)
            b.drive(be_k, be_a, "rtn", gate=(self.dev_be, {0}), **kw)
        self.npn = npn
        self.be_nets = (pn["B"], pn["E"])

    def probes(self, ctx):
        pn = {k.upper(): v for k, v in self.pins}
        p = self.params
        s = 1.0 if self.npn else -1.0
        vbe, vbc, vce = _vdiff(ctx, pn["B"], pn["E"]), _vdiff(ctx, pn["B"], pn["C"]), _vdiff(ctx, pn["C"], pn["E"])

        def junction(y, vf, ron, bv, rz):
            return np.where(y > vf, (y - vf) / ron, np.where(y < -bv, (y + bv) / rz, y * G_OFF))

        def currents(V):
            ybe, ybc = s * vbe(V), s * vbc(V)
            i_f = np.where(ybe > p["vbe"], (ybe - p["vbe"]) / p["re"], 0.0)
            i_r = np.where(ybc > p["vbe"], (ybc - p["vbe"]) / p["re"], 0.0)
            j_be = junction(ybe, p["vbe"], p["re"] * p["beta"], p["bv_ebo"], p["rz_eb"])
            j_bc = junction(ybc, p["vbe"], p["re"] * p["beta_r"], p["bv_cbo"], 100.0)
            ib = s * (j_be + j_bc)
            ic = s * (i_f - i_r - j_bc)
            return ib, ic
        return [("VBE", "U база–эмиттер", "В", vbe), ("VCE", "U коллектор–эмиттер", "В", vce),
                ("IB", "ток базы (− = пробой Э–Б)", "А", lambda V: currents(V)[0]),
                ("IC", "ток коллектора", "А", lambda V: currents(V)[1]),
                ("IE", "ток эмиттера (из прибора)", "А", lambda V: sum(currents(V)))]


class OpAmp(Element):
    """Микросхема DIP с ОУ или компараторами. Модель канала: крутизна gm → внутренний узел (Rp ‖ Cp),
    ограничение тока Is = SR·Cp (скорость нарастания), выход не выходит за V+−drop и V−+vol,
    выходное сопротивление rout (или открытый коллектор)."""
    kind = "opamp"

    def build(self, b, ctx):
        lay = MD.DIP_PINOUTS[MD.dip_layout(self.part.get("model", ""))]
        pn = dict(self.pins)
        p = self.params
        dT = ctx["proj"]["temp_c"] - 25.0
        A0 = 10 ** (p["a0_db"] / 20)
        gm = A0 / RP_OPAMP
        Cp = gm / (2 * math.pi * p["gbw_mhz"] * 1e6)
        Is = p["sr_v_us"] * 1e6 * Cp
        Is_f = (p.get("sr_fall_v_us") or p["sr_v_us"]) * 1e6 * Cp
        self.vcc_net, self.vee_net = pn.get(str(lay["vcc"]), "0"), pn.get(str(lay["vee"]), "0")
        vcc = b.node(self.vcc_net)
        vee = b.node(self.vee_net)

        def db(x):          # дБ подавления → доля, приведённая ко входу (0 дБ = «идеально» = 0)
            return 10 ** (-x / 20) if x else 0.0
        k_ps, k_cm, k_x = db(p.get("psrr_db", 0)), db(p.get("cmrr_db", 0)), db(p.get("xtalk_db", 0))
        vos = (p["vos_mv"] + p.get("vos_tc_uv", 0) / 1000 * dT) / 1000
        ib, ios = p.get("ib_na", 0) * 1e-9, p.get("ios_na", 0) * 1e-9
        chans = [(ci, po, pm, pp) for ci, (po, pm, pp) in enumerate(lay["ch"]) if str(po) in pn]
        outs = {ci: b.node(pn[str(po)]) for ci, po, _, _ in chans}
        self.channels = []
        from .engine import Stamp
        for ci, po, pm, pp in chans:
            out, inm, inp = outs[ci], b.node(pn.get(str(pm), "0")), b.node(pn.get(str(pp), "0"))
            vi = b.node(f"{self.key}:{'ABCD'[ci]}:int")
            b.conductance(vi, -1, 1.0 / RP_OPAMP)
            b.capacitor(vi, -1, Cp)
            # входное напряжение с учётом смещения, питания, синфазного сигнала и соседнего канала:
            # vd = U+ − U− + vos + k_ps·(Uпит − 5) + k_cm·(Uсф − Uпит/2) + k_x·(Uвых_соседа − Uпит/2)
            w = {inp: 1.0, inm: -1.0}
            w0 = vos - 5.0 * k_ps

            def add(node, c):
                if node >= 0 and c:
                    w[node] = w.get(node, 0.0) + c
            add(vcc, k_ps)
            add(vee, -k_ps)
            if k_cm:
                add(inp, k_cm / 2)
                add(inm, k_cm / 2)
                add(vcc, -k_cm / 2)
                add(vee, -k_cm / 2)
            if k_x:
                for cj, on in outs.items():
                    if cj != ci:
                        add(on, k_x)
                        add(vcc, -k_x / 2)
                        add(vee, -k_x / 2)
            wg = {j: gm * c for j, c in w.items()}
            s0, s1, s2 = Stamp(), Stamp(), Stamp()
            s0.B(vi, -Is_f)
            s1.current(-1, vi, wg, gm * w0)
            s2.B(vi, Is)
            b.device(wg, gm * w0, (-Is_f, Is), [s0, s1, s2], f"{self.key}:{ci}:slew")
            # ограничение сверху: vi ≤ v(V+) − drop
            h0, h1 = Stamp(), Stamp()
            h1.current(vi, -1, {vi: G_CLAMP, vcc: -G_CLAMP}, G_CLAMP * p["voh_drop"])
            b.device({vi: 1.0, vcc: -1.0}, p["voh_drop"], (0.0,), [h0, h1], f"{self.key}:{ci}:hi")
            l0, l1 = Stamp(), Stamp()
            l0.current(vi, -1, {vi: G_CLAMP, vee: -G_CLAMP}, -G_CLAMP * p["vol"])
            b.device({vi: 1.0, vee: -1.0}, -p["vol"], (0.0,), [l0, l1], f"{self.key}:{ci}:lo")
            if p.get("en_nv"):
                b.drive(-1, vi, "white", density=gm * p["en_nv"] * 1e-9)
                if p.get("en_fc_hz"):
                    fc = p["en_fc_hz"]
                    b.drive(-1, vi, "pink", density=gm * p["en_nv"] * 1e-9, f_c=fc, f_lo=1.0, f_hi=max(10 * fc, 2.0))
            # входные токи (p-n-p вход LM358: ток вытекает из выводов во внешнюю цепь)
            if ib or ios:
                b.base.B(inp, ib + ios / 2)
                b.base.B(inm, ib - ios / 2)
                b.base.B(vee, -2 * ib)
            if p.get("iq_ma"):
                b.base.current(vcc, vee, {}, p["iq_ma"] * 1e-3)
            go = 1.0 / max(p["rout"], 1e-3)
            if p.get("open_collector"):
                o0, o1 = Stamp(), Stamp()
                o0.conductance(out, vee, go)
                b.device({vi: 1.0, vcc: -0.5, vee: -0.5}, 0.0, (0.0,), [o0, o1], f"{self.key}:{ci}:oc")
            else:
                st = b.base
                st.current(-1, out, {vi: go, out: -go})
            self.channels.append({"name": "ABCD"[ci], "out": pn[str(po)], "inm": pn.get(str(pm), "0"),
                                  "inp": pn.get(str(pp), "0"), "int": f"{self.key}:{'ABCD'[ci]}:int"})

    def probes(self, ctx):
        out = []
        for ch in self.channels:
            c = ch["name"]
            out += [(f"{c}.out", f"канал {c}: выход ({ch['out']})", "В", _vnet(ctx, ch["out"])),
                    (f"{c}.inp", f"канал {c}: вход + ({ch['inp']})", "В", _vnet(ctx, ch["inp"])),
                    (f"{c}.inm", f"канал {c}: вход − ({ch['inm']})", "В", _vnet(ctx, ch["inm"])),
                    (f"{c}.vd", f"канал {c}: U+ − U−", "В", _vdiff(ctx, ch["inp"], ch["inm"]))]
        out.append(("VCC", f"питание V+ ({self.vcc_net})", "В", _vdiff(ctx, self.vcc_net, self.vee_net)))
        return out


# ------------------------------------------------------------------ источники и ESP32

class Source(Element):
    kind = "source"

    def _pn(self):
        d = dict(self.pins)
        p = d.get("+") or d.get("P") or d.get("1") or (self.pins[0][1] if self.pins else "0")
        n = d.get("-") or d.get("−") or d.get("N") or d.get("2") or (self.pins[1][1] if len(self.pins) > 1 else "0")
        return p, n

    def build(self, b, ctx):
        pnet, nnet = self._pn()
        p = self.params
        pi, ni = b.node(pnet), b.node(nnet)
        g = 1.0 / p["rout"]
        V = p["V"] + p.get("tc_mv", 0) / 1000 * (ctx["proj"]["temp_c"] - 25.0)
        self.src = b.source(self.key, pi, ni, g, V)
        if p.get("ripple_mv"):
            b.drive(ni, pi, "sine", amp=p["ripple_mv"] / 1000 * g, freq=p["ripple_hz"])
        if p.get("noise_uV"):
            b.drive(ni, pi, "white", density=p["noise_uV"] * 1e-6 * g)

    def post_engine(self, eng, ctx):
        if self.params.get("drift_mv"):
            eng.add_drift(self.key, self.params["drift_mv"] / 1000, self.params.get("drift_s", 60))

    def probes(self, ctx):
        pnet, nnet = self._pn()
        v = _vdiff(ctx, pnet, nnet)
        p = self.params
        return [("V", "напряжение на выходе", "В", v),
                ("I", "ток нагрузки", "А", lambda V: (p["V"] - v(V)) / p["rout"])]


ESP_DAC_PINS = ("IO25", "IO26")


class ESP32(Element):
    """ESP32 DevKit: ЦАП на IO25/IO26 (источник с выходным сопротивлением и ошибкой каждого кода),
    3V3 и VIN — источники, остальные IO — входы с ёмкостью; GPIO/АЦП читает виртуальная прошивка."""
    kind = "esp32"

    def build(self, b, ctx):
        p = self.params
        pn = dict(self.pins)
        gnd = next((pn[k] for k in pn if k.upper().startswith("GND")), "0")
        self.gnd_net = gnd
        gi = b.node(gnd)
        self.src = {}
        if "3V3" in pn:
            n3 = b.node(pn["3V3"])
            g3 = 1 / p["r3v3"]
            self.src["3V3"] = b.source(f"{self.key}:3V3", n3, gi, g3, p["v3v3"])
            if p.get("v3v3_noise_uV"):
                b.drive(gi, n3, "white", density=p["v3v3_noise_uV"] * 1e-6 * g3)
            if p.get("v3v3_ripple_mv"):
                b.drive(gi, n3, "sine", amp=p["v3v3_ripple_mv"] / 1000 * g3, freq=p["v3v3_ripple_khz"] * 1e3)
        for vin in ("VIN", "5V"):
            if vin in pn:
                nv = b.node(pn[vin])
                gv = 1 / p["rvin"]
                self.src[vin] = b.source(f"{self.key}:{vin}", nv, gi, gv, p["vin"])
                if p.get("vin_noise_uV"):
                    b.drive(gi, nv, "white", density=p["vin_noise_uV"] * 1e-6 * gv)
                if p.get("vin_ripple_mv"):
                    b.drive(gi, nv, "sine", amp=p["vin_ripple_mv"] / 1000 * gv, freq=p["vin_ripple_khz"] * 1e3)
        self.codes = {}
        import hashlib
        h = hashlib.sha256(f"{ctx['proj']['seed']}:{self.key}:inl".encode()).digest()
        rng = np.random.default_rng(int.from_bytes(h[:8], "little"))
        self.inl = {}
        self.dac_w = {}
        mism = ctx["proj"].get("mismatch")
        for dp, wkey in zip(ESP_DAC_PINS, ("dac_w_a", "dac_w_b")):
            w = _weights(p.get(wkey, ""))
            if mism and p.get("dac_bit_sigma_pct"):
                w = w * (1 + rng.standard_normal(8) * p["dac_bit_sigma_pct"] / 100)
            self.dac_w[dp] = w
        for dp in ESP_DAC_PINS:
            if dp in pn:
                self.inl[dp] = rng.standard_normal(256) * p["dac_inl_mv"] / 1000
                self.codes[dp] = 128
                g = 1 / p["dac_rout"]
                n = b.node(pn[dp])
                self.src[dp] = b.source(f"{self.key}:{dp}", n, gi, g, self.dac_volts(dp, 128))
                if p.get("dac_noise_uV"):
                    b.drive(gi, n, "white", density=p["dac_noise_uV"] * 1e-6 * g)
        # общая для всех входов нелинейность АЦП: гладкая случайная кривая (несколько гармоник)
        hr = np.random.default_rng(int.from_bytes(hashlib.sha256(f"{ctx['proj']['seed']}:{self.key}:adc".encode()).digest()[:8], "little"))
        self.adc_harm = [(k, hr.uniform(0, 2 * math.pi), hr.standard_normal() / k) for k in range(1, 9)]
        norm = math.sqrt(sum(a * a for _, _, a in self.adc_harm) / 2) or 1.0
        self.adc_harm = [(k, ph, a / norm) for k, ph, a in self.adc_harm]
        cin = p.get("gpio_cin_pf", 0) * 1e-12
        use = ctx.get("net_use", {})
        for name, net in pn.items():
            if name.upper().startswith("IO") and name not in ESP_DAC_PINS and cin and use.get(net, 0) > 1:
                b.capacitor(b.node(net), gi, cin)

    def post_engine(self, eng, ctx):
        p = self.params
        if p.get("v3v3_drift_mv") and "3V3" in self.src:
            eng.add_drift(f"{self.key}:3V3", p["v3v3_drift_mv"] / 1000, p.get("v3v3_drift_s", 30))
        if p.get("dac_drift_uv"):
            for dp in ESP_DAC_PINS:
                if dp in self.src:
                    eng.add_drift(f"{self.key}:{dp}", p["dac_drift_uv"] * 1e-6, p.get("dac_drift_s", 60))

    def adc_error_mv(self, mv: float) -> float:
        """Систематическая ошибка АЦП (мВ) при входе mv: одна и та же для всех выводов этой ESP32."""
        a = self.params.get("adc_inl_mv", 0)
        if not a:
            return 0.0
        x = min(max(mv / 3300.0, 0.0), 1.0)
        return a * sum(c * math.sin(2 * math.pi * k * x / 2 + ph) for k, ph, c in self.adc_harm)

    def digital(self, v, init=None, rng=None):
        """Логический уровень входа GPIO: порог, гистерезис и (в точной модели) шум входного буфера."""
        p = self.params
        if p.get("gpio_noise_mv") and rng is not None:
            v = v + rng.standard_normal(len(v)) * (p["gpio_noise_mv"] / 1000)
        return digitize(v, p["gpio_vth"], p["gpio_hyst"], init=init)

    def dac_volts(self, pin, code):
        p = self.params
        code = int(min(max(code, 0), 255))
        w = self.dac_w.get(pin)
        eff = code if w is None else float(sum(w[i] * (1 << i) for i in range(8) if code >> i & 1))
        return (p["dac_offset_mv"] + eff * p["dac_lsb_mv"]) / 1000 + self.inl[pin][code]

    def probes(self, ctx):
        out = []
        p = self.params
        for name, net in self.pins:
            if name.upper().startswith("GND") or net == self.gnd_net:
                continue
            f = _vdiff(ctx, net, self.gnd_net)
            out.append((f"V.{name}", f"{name} ({net})", "В", f))
            if name.upper().startswith("IO") and name not in ESP_DAC_PINS:
                out.append((f"D.{name}", f"{name}: логический уровень", "лог", (lambda f: lambda V: digitize(
                    f(V), p["gpio_vth"], p["gpio_hyst"]).astype(np.float32))(f)))
        return out


def _weights(text) -> np.ndarray:
    """«1.001,1.008,…» → 8 весов разрядов ЦАП (пусто или ошибка — идеальные)."""
    try:
        w = [float(x) for x in str(text or "").replace(";", ",").split(",") if x.strip()]
    except ValueError:
        w = []
    return np.array(w[:8] + [1.0] * (8 - len(w[:8]))) if w else np.ones(8)


def digitize(v, vth, hyst, init=None):
    """Логический уровень входа с гистерезисом: выше vth+h/2 → 1, ниже vth−h/2 → 0, между — как было."""
    hi, lo = vth + hyst / 2, vth - hyst / 2
    st = np.full(len(v), np.nan)
    st[v >= hi] = 1
    st[v <= lo] = 0
    if len(st) and np.isnan(st[0]):
        st[0] = (1 if v[0] >= vth else 0) if init is None else init
    # протянуть последнее определённое значение вперёд
    idx = np.where(~np.isnan(st), np.arange(len(st)), 0)
    np.maximum.accumulate(idx, out=idx)
    return st[idx].astype(np.uint8)


class Unmodeled(Element):
    kind = "unmodeled"


ELEMENTS = {"resistor": Resistor, "capacitor": Capacitor, "pot": Pot, "diode": Diode, "led": Diode,
            "transistor": Transistor, "opamp": OpAmp, "source": Source, "esp32": ESP32}


# ------------------------------------------------------------------ схема целиком

class Circuit:
    """Собранная схема: элементы, движок, щупы."""

    def __init__(self, parts: list[dict], sim: dict | None = None, dt: float | None = None):
        sim = sim or {}
        self.proj = MD.project_params(sim)
        self.overrides = sim.get("parts", {}) or {}
        self.warnings: list[str] = []
        self.elements: dict[str, Element] = {}
        self.b = Builder()
        use: dict[str, int] = {}
        for part in parts:
            for _, net in _pins(part):
                use[net] = use.get(net, 0) + 1
        self.net_use = use
        ctx = {"proj": self.proj, "node": self.b.node, "net_use": use}
        for part in parts:
            el = self._make(part)
            if el is None:
                continue
            try:
                el.build(self.b, ctx)
            except (KeyError, SimError) as e:
                self.warnings.append(f"{part['key']}: не удалось построить модель ({e})")
                continue
            self.elements[part["key"]] = el
        dt = dt or self.proj["dt_us"] * 1e-6
        self.engine = Engine(self.b, dt, seed=int(self.proj["seed"]), temp_c=self.proj["temp_c"])
        self.level = MD.level_of(self.proj)
        for el in self.elements.values():
            el.post_engine(self.engine, ctx)
        self.ctx = {"proj": self.proj, "node": lambda net: self.b.nodes.get(net, -1),
                    "dt_rec": lambda: self._dt_rec}
        self._dt_rec = dt
        self.nets = sorted(n for n in self.b.node_names if ":" not in n)

    def _make(self, part):
        kind = part.get("kind", "")
        if kind in ("wire", "tag"):
            return None
        mk = MD.model_kind(kind, part.get("model", ""))
        if mk == "dip":
            self.warnings.append(f"{part['key']}: микросхема «{part.get('model') or '?'}» не моделируется "
                                 f"(известны: {', '.join(sorted(MD.DIP_LAYOUT))})")
            return None
        cls = ELEMENTS.get(mk)
        if cls is None:
            self.warnings.append(f"{part['key']}: вид «{kind}» не моделируется")
            return None
        params = MD.resolve(mk, part.get("model", ""), part.get("value"), part.get("sim"),
                            self.overrides.get(part["key"]), level=MD.level_of(self.proj))
        if self.proj["mismatch"]:
            params = MD.apply_mismatch(mk, params, part["key"], int(self.proj["seed"]))
        return cls(part, params)

    # --- удобства
    def esps(self) -> list:
        return [el for el in self.elements.values() if isinstance(el, ESP32)]

    def esp(self, key: str | None = None) -> ESP32 | None:
        for k, el in self.elements.items():
            if isinstance(el, ESP32) and (key is None or k == key or el.part.get("inst") == key
                                          or el.part.get("id") == key):
                return el
        return None

    def esp_score(self, el, pins: list[str]) -> tuple:
        """Насколько эта ESP32 похожа на рабочую: сколько выводов прошивки у неё есть (стоит на макетке
        целиком), сколько из них подключено к другим деталям, сколько выводов вообще."""
        pn = dict(el.pins)
        return (sum(1 for p in pins if p in pn),
                sum(1 for p in pins if p in pn and self.net_use.get(pn[p], 0) > 1), len(pn))

    def dc(self):
        self.engine.dc()
        self.check_power()

    def check_power(self):
        """После рабочей точки: ОУ без питания или с перепутанной полярностью — частая ошибка в схеме,
        а симуляция с ней «работает», только не как настоящая макетка."""
        for el in self.elements.values():
            if not isinstance(el, OpAmp) or not hasattr(el, "vcc_net"):
                continue
            try:
                v = self.engine.voltage(el.vcc_net) - self.engine.voltage(el.vee_net)
            except Exception:  # noqa: BLE001
                continue
            if v < 2.5:
                why = "перепутана полярность питания" if v < -0.5 else "питание не подключено"
                w = (f"{el.key}: на питании ОУ {v:+.2f} В ({el.vcc_net} − {el.vee_net}) — {why}?")
                if w not in self.warnings:
                    self.warnings.append(w)
        for el in self.elements.values():     # источник шума p-бита: переход Э–Б должен быть в пробое
            if not isinstance(el, Transistor) or not el.params.get("noise_uV") or not hasattr(el, "be_nets"):
                continue
            nb, ne = el.be_nets
            veb = (self.engine.voltage(ne) - self.engine.voltage(nb)) * (1 if el.npn else -1)
            bv = el.params["bv_ebo"]
            if veb < 0.97 * bv:
                w = (f"{el.key}: переход Э–Б не в лавинном пробое (Uэб = {veb:+.2f} В, нужно ≈{bv:g} В) — "
                     "шума нет, бит не будет переключаться. Проверьте питание (V9, полярность источника).")
                if w not in self.warnings:
                    self.warnings.append(w)

    def run_record(self, t: float, every: int = 1):
        """Досчитать t секунд, записав все узлы. Возвращает (время, V)."""
        eng = self.engine
        steps = max(1, int(round(t / eng.dt)))
        t0 = eng.t
        V = eng.run(steps, rec_all=True, every=every)
        self._dt_rec = eng.dt * every
        tt = t0 + (np.arange(len(V)) + 1) * eng.dt * every
        return tt, V

    def probe_list(self, key: str) -> list:
        el = self.elements.get(key)
        if el is None:
            return []
        return el.probes(self.ctx)

    def net_trace(self, net: str, V):
        return _vnet(self.ctx, net)(V)

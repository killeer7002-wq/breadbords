"""Тесты физической симуляции: python3 -m unittest discover -s tools/breadboard/tests"""
import math
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

try:
    import numpy as np
except ImportError:  # симуляция без numpy не работает, остальной редактор — работает
    np = None

PROJ = HERE / "examples"  # примеры из репозитория (projects/ — личная папка, не в git)


def part(key, kind, pins, value="", model="", sim=None):
    return {"key": key, "inst": key.split("/")[0], "id": key.split("/")[-1], "kind": kind, "value": value,
            "model": model, "preset": "", "sim": sim or {}, "pins": pins}


@unittest.skipIf(np is None, "нет numpy")
class TestUnits(unittest.TestCase):
    def test_parse(self):
        from bbkit.sim.units import parse_value as p
        self.assertAlmostEqual(p("100к"), 1e5)
        self.assertAlmostEqual(p("4,7мк"), 4.7e-6)
        self.assertAlmostEqual(p("9,3 В"), 9.3)
        self.assertAlmostEqual(p("2k2"), 2200)
        self.assertAlmostEqual(p("1МОм"), 1e6)
        self.assertIsNone(p("abc"))


@unittest.skipIf(np is None, "нет numpy")
class TestEngine(unittest.TestCase):
    def rc(self):
        from bbkit.sim.circuit import Circuit
        parts = [part("X/V1", "source", [("+", "in"), ("-", "0")], "1 В", sim={"rout": 1e-3}),
                 part("X/R1", "resistor", [("1", "in"), ("2", "out")], "1к", sim={"noise": False}),
                 part("X/C1", "capacitor", [("1", "out"), ("2", "0")], "1мк")]
        return Circuit(parts, {"dt_us": 1.0, "thermal_noise": False})

    def test_rc_charge(self):
        c = self.rc()
        tt, V = c.run_record(3e-3)          # τ = 1 мс, старт с нуля
        v = c.net_trace("out", V)
        i = int(np.argmin(abs(tt - 1e-3)))
        self.assertAlmostEqual(v[i], 1 - math.exp(-1), delta=0.01)

    def test_noninverting_gain(self):
        from bbkit.sim.circuit import Circuit
        pins = [(str(k), n) for k, n in zip(range(1, 9), ["out", "inm", "inp", "0", "0", "0", "x", "vcc"])]
        parts = [part("X/U1", "dip", pins, model="LM358", sim={"en_nv": 0}),
                 part("X/VCC", "source", [("+", "vcc"), ("-", "0")], "5 В"),
                 part("X/VIN", "source", [("+", "inp"), ("-", "0")], "0,2 В"),
                 part("X/RF", "resistor", [("1", "out"), ("2", "inm")], "100к"),
                 part("X/RG", "resistor", [("1", "inm"), ("2", "0")], "10к")]
        c = Circuit(parts, {"thermal_noise": False})
        c.dc()
        self.assertAlmostEqual(c.engine.voltage("out"), 2.2, delta=0.01)   # 0,2 В · 11
        c.engine.set_source("X/VIN", 0.5)       # 5,5 В не помещается: выход упирается в V+ − 1,5
        c.engine.run(4000)
        self.assertAlmostEqual(c.engine.voltage("out"), 3.5, delta=0.02)

    def test_avalanche_breakdown(self):
        from bbkit.sim.circuit import Circuit
        parts = [part("X/V", "source", [("+", "v"), ("-", "0")], "9,3 В"),
                 part("X/R", "resistor", [("1", "v"), ("2", "e")], "100к"),
                 part("X/Q", "transistor", [("C", "c"), ("B", "0"), ("E", "e")], model="2N3904")]
        c = Circuit(parts, {"thermal_noise": False})
        c.dc()
        ve = c.engine.voltage("e")
        self.assertGreater(ve, 7.2)
        self.assertLess(ve, 7.3)              # пробой Э–Б 7,2 В + ток·rz

    def test_fast_matches_numpy(self):
        from bbkit.sim import engine as E
        from bbkit.sim import adapt
        from bbkit.sim.circuit import Circuit
        if E._load_fast() is None:
            self.skipTest("нет компилятора C")
        s, b = adapt.load(PROJ / "pbit2.schematic.json")
        parts, sim, _ = adapt.parts_of(s, b)
        res, rms = [], []
        for fast in (True, False):
            saved = E._FAST
            if not fast:
                E._FAST = None
                E._FAST_ERR = "тест"
            try:
                c = Circuit(parts, sim)
                c.dc()
                res.append(c.engine.run(3000, rec_all=True, noise=False))
                # с шумом: белый шум в C — свой генератор, поэтому сравниваем статистику
                v = c.engine.run(40000, rec_all=True)
                rms.append(v[5000:].std(axis=0))
            finally:
                E._FAST, E._FAST_ERR = saved, ""
        self.assertTrue(np.allclose(res[0], res[1], atol=1e-6))
        big = rms[1] > 1e-3
        self.assertTrue(big.any())
        np.testing.assert_allclose(rms[0][big], rms[1][big], rtol=0.15)


@unittest.skipIf(np is None, "нет numpy")
class TestPrecise(unittest.TestCase):
    """Точная модель (sim.level = «точная»): шумы, дрейф, ЦАП по разрядам, ОУ, калибровка по стенду."""

    def test_pink_psd(self):
        from bbkit.sim.engine import Builder, Engine
        b = Builder()
        n = b.node("x")
        b.conductance(n, -1, 1.0)
        b.drive(-1, n, "pink", density=1e-6, f_c=1e3, f_lo=1, f_hi=1e5)
        e = Engine(b, 0.5e-6, seed=3)
        x = e._new_batch(2 ** 17)[:, 0]
        f = np.fft.rfftfreq(len(x), 0.5e-6)
        P = np.abs(np.fft.rfft(x)) ** 2 * 2 * 0.5e-6 / len(x)
        for fq in (300, 3e3, 3e4):
            m = (f > fq / 1.4) & (f < fq * 1.4)
            self.assertAlmostEqual(math.log10(P[m].mean()), math.log10(1e-12 * 1e3 / fq), delta=0.25)

    def test_asymmetric_rtn(self):
        from bbkit.sim.engine import Builder, Engine
        b = Builder()
        n = b.node("x")
        b.conductance(n, -1, 1.0)
        b.drive(-1, n, "rtn", amp=1.0, t_on=3e-6, t_off=27e-6)
        e = Engine(b, 0.5e-6, seed=1)
        x = np.concatenate([e._new_batch(2048)[:, 0] for _ in range(100)])
        self.assertAlmostEqual(x.mean(), 0.1, delta=0.02)

    def test_drift_keeps_nominal(self):
        from bbkit.sim.circuit import Circuit
        parts = [part("X/V1", "source", [("+", "a"), ("-", "0")], "1 В", sim={"drift_mv": 5, "drift_s": 0.01}),
                 part("X/R1", "resistor", [("1", "a"), ("2", "0")], "1к", sim={"noise": False})]
        c = Circuit(parts, {"dt_us": 10, "thermal_noise": False})
        v = c.engine.run(3000, rec=np.array([c.engine.node_index("a")]))[:, 0]
        self.assertGreater(v.std(), 1e-4)                      # дрейф есть
        self.assertLess(abs(v.mean() - 1.0), 0.02)
        c.engine.set_source("X/V1", 2.0)                       # новый номинал, дрейф сохраняется
        self.assertAlmostEqual(c.engine.get_source("X/V1"), 2.0, delta=0.03)

    def test_levels_resolve(self):
        from bbkit.sim import models as MD
        std = MD.resolve("opamp", "LM358", None, None)
        pr = MD.resolve("opamp", "LM358", None, None, level="точная")
        own = MD.resolve("opamp", "LM358", None, {"gbw_mhz": 0.7}, level="точная")
        self.assertEqual(std["ib_na"], 0)
        self.assertEqual(pr["ib_na"], 20)
        self.assertEqual(pr["gbw_mhz"], 1.5)
        self.assertEqual(own["gbw_mhz"], 0.7)                  # параметр детали важнее уровня
        self.assertEqual(MD.project_params({"level": "точная"})["dt_us"], 0.25)
        self.assertEqual(MD.project_params({"level": "точная", "dt_us": 0.5})["dt_us"], 0.5)
        self.assertEqual(MD.project_params({})["dt_us"], 0.5)

    def test_dac_bit_weights(self):
        from bbkit.sim.circuit import Circuit
        pins = [("IO25", "a"), ("IO26", "b"), ("GND", "0")]
        c = Circuit([part("E/ESP", "esp32", pins)], {"level": "точная"})
        e = c.esp()
        step = [e.dac_volts("IO25", k + 1) - e.dac_volts("IO25", k) for k in range(60, 200)]
        self.assertLess(e.dac_volts("IO25", 128) - e.dac_volts("IO25", 127), 0.008)   # ступенька 127→128
        self.assertAlmostEqual(float(np.mean(step)), 0.01199, delta=0.0006)
        self.assertAlmostEqual(e.dac_volts("IO25", 0), 0.115, delta=0.01)

    def test_opamp_bias_current(self):
        from bbkit.sim.circuit import Circuit
        pins = [(str(k), n) for k, n in zip(range(1, 9), ["out", "out", "inp", "0", "0", "0", "x", "vcc"])]
        mk = lambda lvl: Circuit([part("X/U1", "dip", pins, model="LM358", sim={"en_nv": 0, "vos_mv": 0}),
                                  part("X/VCC", "source", [("+", "vcc"), ("-", "0")], "5 В"),
                                  part("X/VR", "source", [("+", "ref"), ("-", "0")], "1 В"),
                                  part("X/R", "resistor", [("1", "inp"), ("2", "ref")], "100к", sim={"noise": False})],
                                 {"thermal_noise": False, "level": lvl})
        c0, c1 = mk("обычная"), mk("точная")
        c0.dc(); c1.dc()
        self.assertAlmostEqual(c0.engine.voltage("out"), 1.0, delta=0.0005)
        self.assertAlmostEqual(c1.engine.voltage("out") - 1.0, 21e-9 * 1e5, delta=0.0006)   # 20 нА · 100 кОм

    def test_pbit_calibrated(self):
        """Точная модель на примере pbit2: бит переключается, сигмоида несимметрична, как на стенде."""
        from bbkit.sim import adapt
        from bbkit.sim.circuit import Circuit
        s, b = adapt.load(PROJ / "pbit2.schematic.json")
        parts, sim, _ = adapt.parts_of(s, b)
        sim.update({"level": "точная"})
        c = Circuit(parts, sim)
        c.dc()
        self.assertEqual([w for w in c.warnings if "пробое" in w or "питании" in w], [])
        e = c.esp()
        out = c.engine.node_index(dict(e.pins)["IO34"])
        P = []
        for code in (100, 125, 150):
            c.engine.set_source(f"{e.key}:IO25", e.dac_volts("IO25", code))
            c.engine.set_source(f"{e.key}:IO26", e.dac_volts("IO26", code))
            c.engine.run(4000)
            v = c.engine.run(20000, rec=np.array([out]))[:, 0]
            P.append(e.digital(v, rng=c.engine.rng).mean())
        self.assertGreater(P[0], 0.9)
        self.assertLess(P[2], 0.1)
        self.assertTrue(0.05 < P[1] < 0.95)

    def test_bench_timing(self):
        """Точная модель: шаги опроса и late как у прошивки, дребезг PCNT снимается фильтром."""
        from bbkit.sim import adapt
        from bbkit.sim.esp import VirtualESP32
        from bbkit.sim.session import Run
        s, b = adapt.load(PROJ / "pbit2.schematic.json")
        v = VirtualESP32(Run(s, b, sim_over={"level": "точная"}).c, idle=0)

        def kv(line):
            return {k: int(x) for k, x in (w.split("=") for w in line.split()[1:])}
        m = kv(v.handle("meas 1000 0")[0])
        self.assertAlmostEqual(m["cyc"] / 1000, 45, delta=1)
        m = kv(v.handle("meas 1000 100")[0])
        self.assertAlmostEqual(m["cyc"] / 1000, 60, delta=1)
        self.assertEqual(m["late"], 999)
        c = kv(v.handle("cap 1000 0")[0])
        self.assertAlmostEqual(c["cyc"] / 1000, 36, delta=1)
        self.assertAlmostEqual(v._period(1000, cap=True), 1e-6)
        d = np.tile(np.array([0, 0, 1, 1], np.uint8), 50000)       # 99 999 фронтов
        v.glitch_ns = 0
        self.assertAlmostEqual(v._edges(d) / 99999, 1 + v.p["pcnt_bounce_pct"] / 100, delta=0.005)
        v.glitch_ns = 25
        self.assertEqual(v._edges(d), 99999)


@unittest.skipIf(np is None, "нет numpy")
class TestVirtualBench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from bbkit.sim import adapt
        from bbkit.sim.esp import VirtualESP32, SimBench
        from bbkit.sim.session import Run
        s, b = adapt.load(PROJ / "pbit2.schematic.json")
        cls.run_ = Run(s, b)
        cls.v = VirtualESP32(cls.run_.c, idle=2.0)
        cls.b = SimBench(cls.v)

    def test_protocol(self):
        self.assertEqual(self.v.handle("ping"), ["PONG"])
        self.assertTrue(self.v.handle("ver")[0].startswith("VER bench"))
        self.assertEqual(self.v.handle("set 300 -1"), ["OK set 255 0"])
        self.assertTrue(self.v.handle("бред")[0].startswith("ERR"))
        m = self.b._kv(self.v.handle("meas 100 1000")[0])
        for k in ("a", "b", "N", "dt_ns", "n1", "n2", "n11", "f1", "f2", "e1", "e2", "cyc", "late", "glitch"):
            self.assertIn(k, m)

    def test_sigmoid(self):
        p = []
        for code in (100, 126, 160):
            self.b.set(code, code)
            m = self.b.meas(4000, 2000)
            p.append(m["n1"] / m["N"])
        self.assertGreater(p[0], 0.95)
        self.assertLess(p[2], 0.05)
        self.assertTrue(0.05 < p[1] < 0.95)

    def test_cap_roundtrip(self):
        self.b.set(126, 126)
        c = self.b.cap(1001, 1000)
        self.assertEqual(len(c["a_bits"]), 1001)
        self.assertTrue(0 < c["a_bits"].mean() < 1)

    def test_vd(self):
        self.b.set(128, 128)
        r = self.b._kv(self.b._cmd("vd 1 500", "VD"))
        self.assertAlmostEqual(r["mvA_x100"] / 100, 128 * 12.94, delta=25)

    @unittest.skipIf(not hasattr(os, "openpty"), "нет псевдотерминалов")
    def test_pty(self):
        try:
            import serial
        except ImportError:
            self.skipTest("нет pyserial")
        from bbkit.sim.vserial import PtyPort
        port = PtyPort(self.v)
        try:
            s = serial.Serial(port.path, 921600, timeout=5)
            s.reset_input_buffer()
            s.write(b"ping\n")
            self.assertEqual(s.readline().strip(), b"PONG")
            s.close()
        finally:
            port.close()


class TestTerminal(unittest.TestCase):
    """Встроенный терминал и подмена порта: не зависят от numpy и от проекта p-bit."""

    def test_shim_shows_virtual_port(self):
        import subprocess
        import tempfile
        from bbkit.sim.term import shell_env
        with tempfile.TemporaryDirectory() as d:
            env = shell_env("/dev/pts/999", d)
            out = subprocess.run([sys.executable, "-c", "import glob; print(glob.glob('/dev/ttyUSB*'))"],
                                 cwd=d, env=env, capture_output=True, text=True, timeout=20).stdout
        self.assertIn("/dev/pts/999", out)

    @unittest.skipIf(sys.platform == "win32", "нет псевдотерминалов")
    def test_slow_command_no_timeout(self):
        """Пока виртуальная ESP32 считает команду, чтение с коротким таймаутом ждёт ответа."""
        import subprocess
        import tempfile
        import time as _t
        try:
            import serial  # noqa: F401
        except ImportError:
            self.skipTest("нет pyserial")
        from bbkit.sim.term import shell_env
        from bbkit.sim.vserial import PtyPort

        class Slow:
            ready_line = "READY test"

            def handle(self, line):
                _t.sleep(1.5)
                return [f"OK {line}"]
        port = PtyPort(Slow())
        try:
            with tempfile.TemporaryDirectory() as d:
                env = shell_env(port.path, d)
                code = ("import serial, time; s = serial.Serial(%r, timeout=0.2); time.sleep(0.2); "
                        "s.reset_input_buffer(); s.write(b'x\\n'); print(s.readline())") % port.path
                out = subprocess.run([sys.executable, "-c", code], cwd=d, env=env, capture_output=True,
                                     text=True, timeout=30).stdout
        finally:
            port.close()
        self.assertIn("OK x", out)

    def test_pins_from_params_and_header(self):
        import tempfile
        from bbkit.sim.esp import read_pins, DEFAULT_PINS
        with tempfile.NamedTemporaryFile("w", suffix=".h", delete=False) as f:
            f.write("#define PIN_DAC_A 26\n#define PIN_DAC_B 25\nconstexpr int PIN_OUT_A = 32;\n")
        try:
            pins = read_pins(f.name, dict(DEFAULT_PINS))
        finally:
            os.unlink(f.name)
        self.assertEqual((pins["dac_a"], pins["dac_b"], pins["out_a"], pins["out_b"]), (26, 25, 32, 35))

    def test_shell_runs_and_interrupts(self):
        import tempfile
        import time
        from bbkit.sim.term import Terminal

        def wait_for(t, text, pos=0, timeout=10):
            buf, end = "", time.time() + timeout
            while time.time() < end:
                r = t.read(pos)
                buf += r["text"]
                pos = r["pos"]
                if text in buf:
                    return buf, pos
                time.sleep(0.05)
            self.fail(f"нет {text!r} в выводе терминала: {buf!r}")

        with tempfile.TemporaryDirectory() as d:
            t = Terminal(d, None)
            try:
                t.write("echo при$((1+1))вет\n")
                _, pos = wait_for(t, "при2вет")
                t.write("sleep 30; echo НЕ$((0))Т\n")
                time.sleep(0.3)
                t.signal("int")
                t.write("echo после\n")
                buf, _ = wait_for(t, "после\r\n", pos)
                self.assertNotIn("НЕ0Т", buf)
            finally:
                t.close()

    def test_tab_completion(self):
        import tempfile
        from bbkit.sim.term import Terminal
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "мои_данные"))
            t = Terminal(d, None)
            try:
                self.assertEqual(t.complete("ls мои")["items"], ["мои_данные/"])
                self.assertIn("echo", t.complete("ech")["items"])
                self.assertIn("$HOME", t.complete("echo $HO")["items"])
            finally:
                t.close()

    def test_real_shell_env_has_no_virtual_port(self):
        from bbkit.sim.term import shell_env
        env = shell_env("/dev/pts/999", "/tmp", real=True)
        self.assertNotIn("BB_VIRTUAL_SERIAL", env)
        self.assertEqual(env["BB_REAL"], "1")
        self.assertNotIn("bb-sim-shim", env.get("PYTHONPATH", ""))

    def test_utf8_tail(self):
        from bbkit.sim.term import _utf8_tail
        b = "жук".encode()
        self.assertEqual(_utf8_tail(b), 0)
        self.assertEqual(_utf8_tail(b[:-1]), 1)
        self.assertEqual(_utf8_tail(b"ab"), 0)


class TestDeps(unittest.TestCase):
    def test_requirement_names(self):
        from bbkit import deps
        self.assertEqual(deps._pkg_name("numpy>=1.22"), "numpy")
        self.assertEqual(deps._pkg_name("pyserial >=3.4 ; python_version>'3'"), "pyserial")
        reqs = deps.requirements()
        self.assertTrue(any(deps._pkg_name(r) == "numpy" for r in reqs))

    def test_no_auto_deps_switch(self):
        from bbkit import deps
        old = os.environ.get("BB_NO_AUTO_DEPS")
        os.environ["BB_NO_AUTO_DEPS"] = "1"
        try:
            deps.ensure("bb.py", [])          # ничего не ставит и не перезапускает
        finally:
            if old is None:
                del os.environ["BB_NO_AUTO_DEPS"]
            else:
                os.environ["BB_NO_AUTO_DEPS"] = old


class TestWorkspace(unittest.TestCase):
    """Среда: копия проекта, .mounts, зеркала, запуск «на настоящей установке», сравнение."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.src = t / "proj"
        (self.src / "data" / "old").mkdir(parents=True)
        (self.src / "pkg").mkdir()
        (self.src / "pkg" / "a.py").write_text("A = 1\n")
        (self.src / "data" / "old" / "results.json").write_text('{"V0_mV": 1600, "VT_mV": 80}')
        from bbkit.sim.workspace import Workspace
        self.ws = Workspace(self.src, root=t / "env")

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_mounts_and_isolation(self):
        ws = self.ws
        st = ws.sync_from_project()
        self.assertEqual(st["created_mounts"], ["data@real <- data"])
        self.assertTrue((ws.root / "pkg" / "a.py").exists())
        self.assertFalse((ws.root / "data").exists())                 # данные не копируются …
        self.assertTrue((ws.root / "data@real" / "old" / "results.json").exists())   # … а видны как @real
        (ws.root / "data" / "sim").mkdir(parents=True)
        (ws.root / "data" / "sim" / "results.json").write_text('{"V0_mV": 1610, "VT_mV": 80}')
        self.assertFalse((self.src / "data" / "sim").exists())       # запись в среде не попала в проект
        # правка в проекте приходит в среду, правка в среде не затирается молча
        (self.src / "pkg" / "a.py").write_text("A = 2\n")
        (self.src / "pkg" / "b.py").write_text("B = 1\n")
        st = ws.sync_from_project()
        self.assertEqual((ws.root / "pkg" / "a.py").read_text(), "A = 2\n")
        self.assertTrue((ws.root / "pkg" / "b.py").exists())
        c = ws.compare("data/sim", "data@real/old")
        v0 = next(r for r in c["rows"] if r["key"] == "V0_mV")
        self.assertEqual(v0["diff"], -10)

    def test_mirror_export_and_real(self):
        import sys as _sys
        from bbkit.sim.workspace import Mount
        ws = self.ws
        ws.sync_from_project()
        (ws.root / "out").mkdir()
        (ws.root / "out" / "x.txt").write_text("1")
        ws.add_mount(Mount("out", "out", "exported"))
        self.assertIn("out -> exported", (self.src / ".mounts").read_text())
        ws.push_mirrors()
        self.assertEqual((self.src / "exported" / "x.txt").read_text(), "1")
        n, dp = ws.export("pkg", "pkg_copy")
        self.assertEqual(n, 1)
        self.assertTrue((self.src / "pkg_copy" / "a.py").exists())
        code, res = ws.run_real([_sys.executable, "-c",
                                 "import os; os.makedirs('logs2', exist_ok=True); open('logs2/r.txt','w').write('real')"])
        self.assertEqual(code, 0)
        self.assertIn("logs2@real <- logs2", res["added_mounts"])
        self.assertEqual((ws.root / "logs2@real" / "r.txt").read_text(), "real")
        self.assertIn("logs2@real <- logs2", (self.src / ".mounts").read_text())


if __name__ == "__main__":
    unittest.main()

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
        res = []
        for fast in (True, False):
            saved = E._FAST
            if not fast:
                E._FAST = None
                E._FAST_ERR = "тест"
            try:
                c = Circuit(parts, sim)
                c.dc()
                res.append(c.engine.run(3000, rec_all=True))
            finally:
                E._FAST, E._FAST_ERR = saved, ""
        self.assertTrue(np.allclose(res[0], res[1], atol=1e-9))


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

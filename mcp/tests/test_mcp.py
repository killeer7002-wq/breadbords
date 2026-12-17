"""Тесты MCP-сервера макеток: запускают server.py как подпроцесс и говорят с ним по stdio.

    python3 -m unittest discover -s tools/breadboard/mcp/tests
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
SERVER = HERE / "server.py"
EXAMPLES = HERE.parent / "examples"  # примеры из репозитория


class McpClient:
    def __init__(self, projects_dir: str):
        self.p = subprocess.Popen([sys.executable, str(SERVER), "--dir", projects_dir],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.n = 0

    def request(self, method, params=None):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        self.p.stdin.write(json.dumps(msg).encode() + b"\n")
        self.p.stdin.flush()
        resp = json.loads(self.p.stdout.readline())
        assert resp["id"] == self.n, resp
        return resp

    def notify(self, method):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}).encode() + b"\n")
        self.p.stdin.flush()

    def call(self, _tool, **args):
        r = self.request("tools/call", {"name": _tool, "arguments": args})["result"]
        text = "\n".join(c["text"] for c in r["content"] if c["type"] == "text")
        return r["isError"], text

    def ok(self, _tool, **args):
        err, text = self.call(_tool, **args)
        if err:
            raise AssertionError(f"{_tool}: {text}")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def close(self):
        self.p.stdin.close()
        self.p.stdout.close()
        self.p.wait(timeout=10)


class TestMcp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        shutil.copytree(EXAMPLES, self.dir, dirs_exist_ok=True)
        self.c = McpClient(str(self.dir))
        r = self.c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "test", "version": "0"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.c.notify("notifications/initialized")

    def tearDown(self):
        self.c.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_tools_list_and_guide(self):
        names = {t["name"] for t in self.c.request("tools/list")["result"]["tools"]}
        for n in ("bb_guide", "bb_add_parts", "bb_connect", "bb_render", "bb_board_map", "bb_undo",
                  "bb_create_board", "bb_add_instance"):
            self.assertIn(n, names)
        self.assertIn("esp32_devkit_30", self.c.ok("bb_guide"))

    def test_build_board_and_schematic(self):
        c = self.c
        c.ok("bb_create_board", path="boards/amp", title="Усилитель", rows=20)
        self.assertTrue((self.dir / "boards" / "amp.board.json").is_file())
        r = c.ok("bb_add_parts", path="boards/amp", parts=[
            {"kind": "dip", "pin1": "e5", "model": "LM358"},
            {"kind": "resistor", "pins": "b1 b5", "value": "100к"},
            {"kind": "transistor", "pins": "C:d10 B:d11 E:d12"},
            {"kind": "wire", "pins": ["L−1", "a1"]}])
        self.assertIn("U1", r["done"])
        self.assertEqual(r["errors_total"], 0)
        c.ok("bb_set_port", path="boards/amp", name="OUT", hole="g6", dir="out", control=True)
        c.ok("bb_set_port", path="boards/amp", name="GND", hole="L-5", dir="gnd")
        r = c.ok("bb_set_block", path="boards/amp", shape="chip", width=10, sides={"OUT": "right", "GND": "bottom"})
        self.assertEqual(r["errors_total"], 0)
        err, _ = c.call("bb_set_block", path="boards/amp", shape="hexagon")
        self.assertTrue(err)
        err, _ = c.call("bb_set_block", path="boards/amp", sides={"NOPE": "top"})
        self.assertTrue(err)
        c.ok("bb_render", path="boards/amp", block="all")
        self.assertTrue((self.dir / "boards" / "amp_block_all.svg").is_file())
        m = c.ok("bb_board_map", path="boards/amp")
        self.assertIn("@OUT(g,out,упр)", m)

        c.ok("bb_update_board", path="boards/amp", set={"orientation": 90})
        err, _ = c.call("bb_update_board", path="boards/amp", set={"orientation": 45})
        self.assertTrue(err)
        c.ok("bb_create_schematic", path="demo", name="демо")
        c.ok("bb_add_instance", path="demo", id="A1", board="boards/amp.board.json")
        c.ok("bb_add_instance", path="demo", id="A2", board="boards/amp", view="block", rotation=0)
        c.ok("bb_add_instance", path="demo", id="ESP", board="boards/esp32")
        insts = {i["id"]: i for i in c.ok("bb_get", path="demo")["data"]["instances"]}
        self.assertEqual(insts["A1"]["rotation"], 90)   # из orientation макетки
        self.assertEqual(insts["A2"]["rotation"], 0)    # явно задан
        c.ok("bb_connect", path="demo", **{"from": "A1.OUT", "to": "ESP.IO34"})
        c.ok("bb_connect", path="demo", **{"from": "A1.GND", "to": "ESP.GND"})
        c.ok("bb_connect", path="demo", **{"from": "A2.OUT", "to": "ESP.IO35"})
        err, text = c.call("bb_connect", path="demo", **{"from": "A1.NOPE", "to": "ESP.IO34"})
        self.assertTrue(err)
        self.assertIn("A1.OUT", text)
        self.assertTrue(c.ok("bb_validate", path="demo")["ok"])
        # U1 ножка 7 в f6 — в одной полосе с выходом OUT (g6), а он связан с ESP.IO34
        net = c.ok("bb_inspect_net", path="demo", instance="A1", hole="j6")
        self.assertIn("A1/U1.7 @f6 (dip)", net["members"])
        self.assertTrue(any(x.startswith("ESP.IO34") for x in net["members"]))
        spice = c.ok("bb_netlist", path="demo", spice=True)
        self.assertIn("A2_U1", spice)

        # переименование выхода в макетке чинит связи в схеме
        r = c.ok("bb_set_port", path="boards/amp", name="OUT", new_name="Y")
        self.assertTrue(r["schematics_fixed"])
        s = c.ok("bb_get", path="demo")["data"]
        self.assertIn({"from": "A1.Y", "to": "ESP.IO34"}, s["links"])
        self.assertIn({"from": "A2.Y", "to": "ESP.IO35"}, s["links"])
        # переименование экземпляра
        c.ok("bb_update_instance", path="demo", instance="A2", new_id="B2")
        s = c.ok("bb_get", path="demo")["data"]
        self.assertIn({"from": "B2.Y", "to": "ESP.IO35"}, s["links"])
        txt = c.ok("bb_render", path="demo")
        self.assertIn("demo_schematic.svg", txt)
        c.ok("bb_render", path="demo", instance="B2")
        svg = (self.dir / "demo_B2_sheet.svg").read_text(encoding="utf-8").lstrip()
        self.assertTrue(svg.startswith("<svg"))

    def test_multi_links_and_variants(self):
        c = self.c
        c.ok("bb_create_schematic", path="m")
        for iid in ("P1", "P2"):
            c.ok("bb_add_instance", path="m", id=iid, board="boards/pbit1", view="block")
        c.ok("bb_add_instance", path="m", id="ESP", board="boards/esp32")
        c.ok("bb_add_instance", path="m", id="S1", board="boards/pbit1", view="simple")
        c.ok("bb_remove_instance", path="m", instance="S1")
        r = c.ok("bb_connect", path="m", name="GND", ends=["ESP.GND", "P1.GND"])
        self.assertIn("новая", r["done"])
        c.ok("bb_connect", path="m", name="GND", ends=["P2.GND"])
        c.ok("bb_connect", path="m", **{"from": "P1.OUT", "to": "ESP.IO34"})
        s = c.ok("bb_get", path="m")["data"]
        self.assertIn({"name": "GND", "ends": ["ESP.GND", "P1.GND", "P2.GND"]}, s["links"])
        # копия входит в множественную связь, но не в одиночную
        c.ok("bb_copy_instance", path="m", instance="P2", new_id="P3")
        s = c.ok("bb_get", path="m")["data"]
        gnd = next(l for l in s["links"] if l.get("name") == "GND")
        self.assertIn("P3.GND", gnd["ends"])
        # переименование экземпляра чинит концы множественной связи
        c.ok("bb_update_instance", path="m", instance="P3", new_id="Q3")
        s = c.ok("bb_get", path="m")["data"]
        gnd = next(l for l in s["links"] if l.get("name") == "GND")
        self.assertIn("Q3.GND", gnd["ends"])
        net = c.ok("bb_inspect_net", path="m", net="0")
        self.assertTrue(any(x.startswith("Q3.GND") for x in net["members"]))
        # удаление экземпляра убирает только его конец
        c.ok("bb_remove_instance", path="m", instance="Q3")
        s = c.ok("bb_get", path="m")["data"]
        gnd = next(l for l in s["links"] if l.get("name") == "GND")
        self.assertEqual(gnd["ends"], ["ESP.GND", "P1.GND", "P2.GND"])
        c.ok("bb_disconnect", path="m", name="GND", ends=["P2.GND"])
        c.ok("bb_disconnect", path="m", name="GND")
        self.assertFalse(any(l.get("name") == "GND" for l in c.ok("bb_get", path="m")["data"]["links"]))

        # вариант: другой номинал R1 и без J1
        b = c.ok("bb_get", path="boards/pbit1")["data"]
        r1 = next(p for p in b["parts"] if p["kind"] == "resistor")
        j = next(p for p in b["parts"] if p["kind"] == "wire")
        r = c.ok("bb_set_variant", path="boards/pbit1", id="t1", title="тест",
                 parts={r1["id"]: {"value": "1М"}, j["id"]: None})
        self.assertTrue(r["variant_report"]["ok"])
        m = c.ok("bb_board_map", path="boards/pbit1", variant="t1")
        self.assertIn("1М", m)
        c.ok("bb_update_instance", path="m", instance="P2", set={"variant": "t1"})
        self.assertTrue(c.ok("bb_validate", path="m")["ok"])
        err, _ = c.call("bb_update_instance", path="m", instance="P2", set={"variant": "nope"})
        self.assertTrue(err)
        r = c.ok("bb_detach_variant", path="boards/pbit1", id="t1", new_path="boards/pbit1_t1")
        self.assertTrue((self.dir / "boards" / "pbit1_t1.board.json").is_file())
        s = c.ok("bb_get", path="m")["data"]
        p2 = next(i for i in s["instances"] if i["id"] == "P2")
        self.assertEqual(p2["board"], "boards/pbit1_t1.board.json")
        self.assertNotIn("variant", p2)
        self.assertTrue(c.ok("bb_validate", path="m")["ok"])
        self.assertTrue(c.ok("bb_validate", path="variants.schematic.json")["ok"])

    def test_rejects_new_errors_and_undo(self):
        c = self.c
        f = self.dir / "boards" / "pbit2.board.json"
        err, text = c.call("bb_add_parts", path="boards/pbit2", parts=[{"kind": "resistor", "pins": ["a1", "a99"]}])
        self.assertTrue(err)
        self.assertIn("НЕ сохранено", text)
        before = f.read_text(encoding="utf-8")
        c.ok("bb_update_board", path="boards/pbit2", set={"title": "новое"})
        self.assertNotEqual(before, f.read_text(encoding="utf-8"))
        c.ok("bb_undo", path="boards/pbit2")
        self.assertEqual(before, f.read_text(encoding="utf-8"))

    def test_examples_read_only_and_copy(self):
        c = self.c
        files = [f["path"] for f in c.ok("bb_list_files")["files"]]
        self.assertIn("@examples/boards/pbit1.board.json", files)
        self.assertTrue(c.ok("bb_validate", path="@examples/two_pbits.schematic.json")["ok"])
        self.assertIn("U1", c.ok("bb_board_map", path="@examples/boards/pbit1"))
        err, text = c.call("bb_update_board", path="@examples/boards/pbit1", set={"title": "x"})
        self.assertTrue(err)
        self.assertIn("только для чтения", text)
        err, text = c.call("bb_render", path="@examples/boards/pbit1")
        self.assertFalse(err, text)
        r = c.ok("bb_copy_example", path="@examples/two_pbits.schematic.json")
        self.assertTrue((self.dir / r["path"]).is_file())
        self.assertTrue(c.ok("bb_validate", path=r["path"])["ok"])

    def test_rename(self):
        c = self.c
        r = c.ok("bb_rename", **{"from": "boards/pbit1", "to": "boards/pbit_one"})
        self.assertTrue((self.dir / "boards" / "pbit_one.board.json").is_file())
        self.assertFalse((self.dir / "boards" / "pbit1.board.json").exists())
        self.assertTrue(r["updated"])
        self.assertTrue(c.ok("bb_validate", path="two_pbits.schematic.json")["ok"])
        err, _ = c.call("bb_rename", **{"from": "boards/esp32", "to": "boards/pbit2"})
        self.assertTrue(err)
        # папки: создать, перенести всю boards/ туда, схемы остаются целыми
        c.ok("bb_mkdir", path="lib")
        self.assertIn("lib", c.ok("bb_list_files")["dirs"])
        r = c.ok("bb_rename", **{"from": "boards", "to": "lib/boards"})
        self.assertEqual(r["kind"], "dir")
        self.assertTrue((self.dir / "lib" / "boards" / "esp32.board.json").is_file())
        self.assertTrue(c.ok("bb_validate", path="two_pbits.schematic.json")["ok"])
        c.ok("bb_mkdir", path="empty")
        c.ok("bb_rmdir", path="empty")
        err, _ = c.call("bb_rmdir", path="lib")
        self.assertTrue(err)

    def test_existing_examples_and_paths(self):
        c = self.c
        files = c.ok("bb_list_files")["files"]
        kinds = {f["path"]: f.get("kind") for f in files}
        self.assertEqual(kinds.get("pbit2.schematic.json"), "schematic")
        self.assertEqual(kinds.get("boards/pbit1.board.json"), "board")
        self.assertTrue(c.ok("bb_validate", path="pbit2.schematic.json")["ok"])
        self.assertIn("ESP", c.ok("bb_board_map", path="boards/esp32"))
        err, text = c.call("bb_get", path="../../etc/passwd")
        self.assertTrue(err)
        self.assertIn("вне папки", text)


if __name__ == "__main__":
    unittest.main()

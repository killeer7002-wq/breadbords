"""python3 -m unittest discover -s tools/breadboard/tests   (или pytest tools/breadboard/tests)"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bbkit import model as M, render as R  # noqa: E402

PBIT = {"format": "pbit-board/2", "id": "pb", "rows": 10, "parts": [
    {"id": "R1", "kind": "resistor", "pins": ["a1", "a5"], "value": "10к"},
    {"id": "J1", "kind": "wire", "pins": ["L-5", "b5"]},
    {"id": "U1", "kind": "dip", "size": 8, "pin1": "e2", "model": "LM358"},
    {"id": "C1", "kind": "capacitor", "pins": ["j1", "R−1"], "value": "100н"},
], "ports": [{"name": "OUT", "hole": "c1", "dir": "out", "control": True},
             {"name": "GND", "hole": "L-1", "dir": "gnd"},
             {"name": "AUX", "hole": "j9", "dir": "io"}]}
ESPB = {"format": "pbit-board/2", "id": "esp", "rows": 20, "parts": [
    {"id": "ESP", "kind": "esp32", "preset": "esp32_devkit_30", "pin1": "c3"},
    {"id": "BAT", "kind": "source", "pins": ["a19", "L-19"], "value": "9,3 В"},
    {"id": "J1", "kind": "wire", "pins": ["a16", "L-16"]},
], "ports": [{"name": "IO34", "hole": "a6", "dir": "in", "control": True},
             {"name": "GND", "hole": "L-2", "dir": "gnd"}]}


def sch():
    s = M.normalize_schematic({"name": "t", "instances": [
        {"id": "P1", "board": "pb.board.json"}, {"id": "P2", "board": "pb.board.json", "view": "block"},
        {"id": "E", "board": "esp.board.json"}],
        "links": [{"from": "P1.OUT", "to": "E.IO34"}, {"from": "P1.GND", "to": "E.GND"},
                  {"from": "P2.GND", "to": "E.GND"}]})
    return s, {"pb.board.json": M.normalize_board(PBIT), "esp.board.json": M.normalize_board(ESPB)}


class TestModel(unittest.TestCase):
    def test_norm_hole(self):
        self.assertEqual(M.norm_hole("L−5"), "L-5")
        self.assertEqual(M.norm_hole(" r+ 12"), "R+12")
        self.assertEqual(M.norm_hole("A7"), "a7")
        with self.assertRaises(M.ProjectError):
            M.norm_hole("k3")

    def test_dip_and_esp_legs(self):
        legs = M.part_legs({"id": "U", "kind": "dip", "size": 8, "pin1": "e6"})
        self.assertEqual([h for _, h in legs], ["e6", "e7", "e8", "e9", "f9", "f8", "f7", "f6"])
        legs = M.part_legs({"id": "U", "kind": "dip", "size": 8, "pin1": "f9"})
        self.assertEqual([h for _, h in legs], ["f9", "f8", "f7", "f6", "e6", "e7", "e8", "e9"])
        legs = dict(M.part_legs({"id": "E", "kind": "esp32", "pin1": "c3"}))
        self.assertEqual(legs["EN"], "c3")
        self.assertEqual(legs["IO34"], "c6")
        self.assertEqual(legs["IO23"], "h3")  # правый столбец — зеркальный c -> h

    def test_validate(self):
        s, b = sch()
        rep = M.validate_schematic(s, b)
        self.assertTrue(rep.ok, rep.errors)
        s["links"].append({"from": "P1.NOPE", "to": "E.IO34"})
        s["instances"].append({"id": "P1", "board": "pb.board.json"})
        s["instances"].append({"id": "X", "board": "missing.board.json"})
        rep = M.validate_schematic(s, b)
        self.assertTrue(any("NOPE" in e for e in rep.errors))
        self.assertTrue(any("повторяется id экземпляра" in e for e in rep.errors))
        self.assertTrue(any("missing" in e for e in rep.errors))

    def test_board_warnings(self):
        b = M.normalize_board(PBIT)
        b["parts"].append({"id": "R2", "kind": "resistor", "pins": ["a1", "a11"]})
        b["parts"].append({"id": "R9", "kind": "resistor", "pins": ["a8", "e8"]})
        rep = M.validate_board(b)
        self.assertTrue(any("вне макетки" in e for e in rep.errors))
        self.assertTrue(any("a1" in w for w in rep.warnings))
        self.assertTrue(any("закорочена" in w for w in rep.warnings))

    def test_netlist_instances(self):
        s, b = sch()
        hn = M.netlist(s, b)["hole_net"]
        self.assertEqual(hn["P1:a1"], hn["E:c6"])        # P1.OUT -> E.IO34 -> ножка IO34 ESP
        self.assertNotEqual(hn["P1:a1"], hn["P2:a1"])    # экземпляры не смешиваются
        self.assertEqual(hn["P1:L-9"], "0")              # земля: выходы dir=gnd
        self.assertEqual(hn["E:h16"], "0")               # GND2 ESP соединён с GND внутри платы

    def test_spice(self):
        s, b = sch()
        sp = M.to_spice(s, b)
        self.assertIn("RP1_R1 E_IO34 0 10k", sp)  # имя цепи — по выходу
        self.assertIn("RP2_R1", sp)
        self.assertIn("VE_BAT", sp)
        self.assertIn("DC 9.3", sp)
        self.assertTrue(sp.strip().endswith(".end"))

    def test_files_roundtrip(self):
        s, b = sch()
        with tempfile.TemporaryDirectory() as d:
            for ref, board in b.items():
                Path(d, ref).write_text(json.dumps(board, ensure_ascii=False))
            Path(d, "x.schematic.json").write_text(json.dumps(s, ensure_ascii=False))
            s2, b2, kind = M.load_any(Path(d, "x.schematic.json"))
            self.assertEqual(kind, "schematic")
            self.assertEqual(set(b2), set(b))
            s3, b3, kind = M.load_any(Path(d, "pb.board.json"))
            self.assertEqual(kind, "board")
            self.assertTrue(M.validate_schematic(s3, b3).ok)


class TestRender(unittest.TestCase):
    def test_schematic_all_rotations(self):
        s, b = sch()
        hn = M.netlist(s, b)["hole_net"]
        for rot in (0, 90, 180, 270):
            for i in s["instances"]:
                i["rotation"] = rot
            svg = R.render_schematic(s, b, interactive=True, hole_net=hn)
            self.assertIn('data-port="P1.OUT"', svg)
            self.assertIn('data-peers="E.IO34"', svg)
            self.assertIn("⇄ P1.OUT", svg)          # у ESP видно, куда подключён выход
            self.assertNotIn("<path", svg)           # связи не рисуются проводами
            R.render_board_sheet(b["pb.board.json"], rotation=rot)

    def test_block_shows_control_and_linked(self):
        s, b = sch()
        names = [p["name"] for p in R.block_ports(b["pb.board.json"], "P2", M.links_of(s))]
        self.assertEqual(names, ["OUT", "GND"])     # AUX не управляющий и не подключён

    def test_rotation_maps_inside(self):
        tf = R.Tf(100, 40, 90, 10, 20)
        self.assertEqual(tf.size, (40, 100))
        self.assertEqual(tf.pt(0, 0), (50, 20))
        self.assertEqual(tf.pt(100, 40), (10, 120))

    def test_examples(self):
        files = sorted((ROOT / "examples").rglob("*.json"))
        self.assertTrue(files, "нет примеров в examples/")
        for f in files:
            if M.file_kind(M.load_json(f)) == "unknown":
                continue  # старые файлы формата 1 и прочий JSON пропускаем
            s, b, _ = M.load_any(f)
            rep = M.validate_schematic(s, b)
            self.assertTrue(rep.ok, f"{f.name}: {rep.errors}")
            self.assertFalse(rep.warnings, f"{f.name}: {rep.warnings}")
            R.render_schematic(s, b)
            for board in b.values():
                R.render_board_sheet(board)
            M.to_spice(s, b)


class TestVariantsAndMulti(unittest.TestCase):
    def board(self):
        b = json.loads(json.dumps(PBIT))
        b["variants"] = [{"id": "v47", "title": "R1 = 47к",
                          "parts": {"R1": {"id": "R1", "kind": "resistor", "pins": ["a1", "a5"], "value": "47к"},
                                    "C1": None}}]
        return M.normalize_board(b)

    def test_apply_and_diff(self):
        b = self.board()
        e = M.apply_variant(b, "v47")
        self.assertEqual(e["variant"], "v47")
        self.assertEqual({p["id"]: p.get("value") for p in e["parts"]}["R1"], "47к")
        self.assertNotIn("C1", {p["id"] for p in e["parts"]})
        d = M.variant_diff(b, e)
        self.assertEqual(set(d["parts"]), {"R1", "C1"})
        self.assertIsNone(d["parts"]["C1"])

    def test_detach(self):
        nb = M.detach_variant(self.board(), "v47", "pb47")
        self.assertEqual(nb["id"], "pb47")
        self.assertNotIn("variant", nb)
        self.assertNotIn("variant_title", nb)
        self.assertTrue(M.validate_board(nb).ok, M.validate_board(nb).errors)
        self.assertNotIn("C1", {p["id"] for p in nb["parts"]})

    def multi(self):
        s, bs = sch()
        bs["pb.board.json"] = self.board()
        s["instances"][1]["variant"] = "v47"
        s["links"] = [{"from": "P1.OUT", "to": "E.IO34"},
                      {"name": "GND", "ends": ["E.GND", "P1.GND", "P2.GND"]}]
        return M.normalize_schematic(s), bs

    def test_instance_variant_in_netlist(self):
        s, bs = self.multi()
        nl = M.netlist(s, bs)
        vals = {(p["inst"], p["id"]): p.get("value") for p in nl["parts"]}
        self.assertEqual(vals[("P1", "R1")], "10к")
        self.assertEqual(vals[("P2", "R1")], "47к")
        self.assertIn(("P1", "C1"), vals)
        self.assertNotIn(("P2", "C1"), vals)

    def test_multi_link_netlist(self):
        s, bs = self.multi()
        nl = M.netlist(s, bs)
        hn = nl["hole_net"]
        self.assertEqual(hn["P1:L-1"], hn["P2:L-1"])
        self.assertEqual(hn["P1:L-1"], hn["E:L-2"])
        self.assertEqual(M.peer_labels(s)["P1.GND"], ["GND (3)"])

    def test_copy_instance(self):
        s, bs = self.multi()
        nid = M.copy_instance(s, "P2")
        cp = M.find_instance(s, nid)
        self.assertEqual(cp["variant"], "v47")
        multi = [l for l in s["links"] if M.is_multi(l)][0]
        self.assertIn(f"{nid}.GND", multi["ends"])
        self.assertEqual(len(s["links"]), 2)  # одиночная связь не скопировалась
        nid2 = M.copy_instance(s, "P1")
        self.assertFalse(any(f"{nid2}.OUT" in M.link_ends(l) for l in s["links"]))

    def test_unknown_variant(self):
        s, bs = self.multi()
        s["instances"][1]["variant"] = "nope"
        rep = M.validate_schematic(s, bs)
        self.assertTrue(any("nope" in e for e in rep.errors), rep.errors)


class TestViews(unittest.TestCase):
    def test_three_views(self):
        s, b = sch()
        pb = b["pb.board.json"]
        peers = M.links_of(s)
        names = lambda v: [p["name"] for p in R.block_ports(pb, "P1", peers, v)]
        self.assertEqual(names("simple"), ["OUT"])              # только управляющие
        self.assertEqual(set(names("block")), {"OUT", "GND"})   # + подключённые
        s["instances"][0]["view"] = "simple"
        self.assertTrue(M.validate_schematic(s, b).ok)
        svg = R.render_schematic(s, b, interactive=True)
        self.assertIn('data-port="P1.OUT"', svg)
        self.assertNotIn('data-port="P1.GND"', svg)
        self.assertIn("скрыто", svg)
        s["instances"][0]["view"] = "tiny"
        self.assertFalse(M.validate_schematic(s, b).ok)


class TestBlockShape(unittest.TestCase):
    def test_block_config(self):
        s, b = sch()
        pb = b["pb.board.json"]
        pb["block"] = {"shape": "chip", "width": 12, "label": "мой блок",
                       "sides": {"GND": "bottom", "OUT": "top", "AUX": "left"}, "order": ["AUX"]}
        self.assertTrue(M.validate_board(pb).ok)
        L = R.block_layout(pb, "P1", {}, "all")
        sides = {p["name"]: sd for p, sd, _ in L["pos"]}
        self.assertEqual(sides, {"GND": "bottom", "OUT": "top", "AUX": "left"})
        self.assertGreaterEqual(L["w"], 12 * R.P)
        s["instances"][0]["view"] = "block"
        svg = R.render_schematic(s, b, interactive=True)
        self.assertIn("мой блок", svg)
        self.assertIn("shape-chip", svg)
        self.assertIn("<svg", R.render_block_preview(pb))
        pb["block"] = {"shape": "star", "sides": {"OUT": "middle", "NOPE": "left"}}
        rep = M.validate_board(pb)
        self.assertEqual(len(rep.errors), 2, rep.errors)
        self.assertTrue(any("NOPE" in w for w in rep.warnings))


class TestExamples(unittest.TestCase):
    def test_copy_and_readonly(self):
        from bbkit import server as S
        with tempfile.TemporaryDirectory() as d:
            st = S.State(Path(d))
            with self.assertRaises(PermissionError):
                st.safe("@examples/two_pbits.schematic.json", write=True)
            self.assertEqual(st.rel(st.safe("@examples/boards/pbit1.board.json")), "@examples/boards/pbit1.board.json")
            r = S.copy_example(st, "@examples/two_pbits.schematic.json")
            self.assertEqual(r["path"], "two_pbits/two_pbits.schematic.json")
            s, b, _ = M.load_any(Path(d) / r["path"])
            self.assertTrue(M.validate_schematic(s, b).ok)
            self.assertEqual(S.copy_example(st, "@examples/two_pbits.schematic.json")["copied"], [])  # та же копия
            # своя правка не перезаписывается: следующая копия идёт в новую папку
            p = Path(d) / "two_pbits/boards/pbit1.board.json"
            p.write_text(p.read_text(encoding="utf-8").replace('"10к"', '"11к"', 1), encoding="utf-8")
            self.assertEqual(S.copy_example(st, "@examples/two_pbits.schematic.json")["path"],
                             "two_pbits_2/two_pbits.schematic.json")
            self.assertIn("11к", p.read_text(encoding="utf-8"))
            self.assertEqual(S.copy_example(st, "@examples/boards/esp32.board.json")["path"], "boards/esp32.board.json")


class TestRename(unittest.TestCase):
    def test_rename_board_and_schematic(self):
        import json
        from bbkit import server as S
        with tempfile.TemporaryDirectory() as d:
            st = S.State(Path(d))
            S.copy_example(st, "@examples/two_pbits.schematic.json")
            sp = Path(d) / "two_pbits/two_pbits.schematic.json"
            # макетка: имя меняется, ссылки в схеме — следом
            r = S.rename_file(st, "two_pbits/boards/pbit1.board.json", "two_pbits/boards/pbit_one")
            self.assertEqual(r["path"], "two_pbits/boards/pbit_one.board.json")
            self.assertEqual(r["updated"], ["two_pbits/two_pbits.schematic.json"])
            refs = {i["board"] for i in json.loads(sp.read_text(encoding="utf-8"))["instances"]}
            self.assertIn("boards/pbit_one.board.json", refs)
            self.assertNotIn("boards/pbit1.board.json", refs)
            s, b, _ = M.load_any(sp)
            self.assertTrue(M.validate_schematic(s, b).ok)
            # схема в другую папку: её относительные ссылки пересчитываются
            r = S.rename_file(st, "two_pbits/two_pbits.schematic.json", "other/main")
            self.assertEqual(r["path"], "other/main.schematic.json")
            s, b, _ = M.load_any(Path(d) / r["path"])
            self.assertEqual(len(b), 2)
            self.assertTrue(M.validate_schematic(s, b).ok)
            self.assertIn("../two_pbits/boards/pbit_one.board.json", {i["board"] for i in s["instances"]})
            # не перезаписывает, примеры не трогает
            S.copy_example(st, "@examples/boards/esp32.board.json")
            with self.assertRaises(ValueError):
                S.rename_file(st, "boards/esp32.board.json", "two_pbits/boards/esp32")
            with self.assertRaises(PermissionError):
                S.rename_file(st, "@examples/boards/pbit1.board.json", "x")


class TestFolders(unittest.TestCase):
    def test_folders(self):
        import json
        from bbkit import server as S
        with tempfile.TemporaryDirectory() as d:
            st = S.State(Path(d))
            S.copy_example(st, "@examples/two_pbits.schematic.json")
            S.make_dir(st, "lab/empty")
            self.assertIn("lab/empty", S.list_dirs(st))
            with self.assertRaises(ValueError):
                S.make_dir(st, "lab/empty")
            # папку с макетками — в другое место: ссылки снаружи обновляются
            r = S.rename_file(st, "two_pbits/boards", "lib/boards")
            self.assertEqual(r["kind"], "dir")
            self.assertEqual(r["updated"], ["two_pbits/two_pbits.schematic.json"])
            s, b, _ = M.load_any(Path(d) / "two_pbits/two_pbits.schematic.json")
            self.assertEqual(len(b), 2)
            self.assertTrue(M.validate_schematic(s, b).ok)
            # папку со схемой — внутрь другой: её пути пересчитываются
            S.rename_file(st, "two_pbits", "lab/two")
            s, b, _ = M.load_any(Path(d) / "lab/two/two_pbits.schematic.json")
            self.assertTrue(M.validate_schematic(s, b).ok)
            self.assertIn("../../lib/boards/pbit1.board.json", {i["board"] for i in s["instances"]})
            # файл в папку перетаскиванием = rename с путём
            S.rename_file(st, "lib/boards/esp32.board.json", "lab/empty/esp32")
            s, b, _ = M.load_any(Path(d) / "lab/two/two_pbits.schematic.json")
            self.assertTrue(M.validate_schematic(s, b).ok)
            with self.assertRaises(ValueError):
                S.rename_file(st, "lab", "lab/inner")
            with self.assertRaises(ValueError):
                S.remove_dir(st, "lab/empty")       # не пустая
            S.make_dir(st, "tmp1")
            S.remove_dir(st, "tmp1")
            self.assertNotIn("tmp1", S.list_dirs(st))


class TestOrientation(unittest.TestCase):
    def test_orientation(self):
        from bbkit import render as R
        b = M.normalize_board(M.load_json(ROOT / "examples/boards/pbit1.board.json"))
        s, bs = M.single_board_schematic(b)
        self.assertFalse(any("ориентация" in e for e in M.validate_schematic(s, bs).errors))
        import re
        size = lambda svg: tuple(float(x) for x in re.search(r'viewBox="[-\d.]+ [-\d.]+ ([\d.]+) ([\d.]+)"', svg).groups())
        w0, h0 = size(R.render_board_interactive(b))
        w1, h1 = size(R.render_board_interactive({**b, "orientation": 90}))
        self.assertAlmostEqual(w0 - 240, h1 - 60, delta=1)
        self.assertAlmostEqual(w1 - 240, h0 - 60, delta=1)
        self.assertEqual(size(R.render_board_interactive({**b, "orientation": 90}, rotation=0)), (w0, h0))
        s, bs = M.single_board_schematic({**b, "orientation": 45})
        self.assertTrue(any("ориентация" in e for e in M.validate_schematic(s, bs).errors))


class TestAssemblyLayers(unittest.TestCase):
    def test_layers(self):
        from bbkit import render as R
        b = M.normalize_board(M.load_json(ROOT / "examples/boards/pbit2.board.json"))
        lays = M.assembly_layers(b)
        self.assertEqual([l["key"] for l in lays][:2], ["wires", "resistors"])
        self.assertEqual(sum(len(l["parts"]) for l in lays), len([p for p in b["parts"] if p["kind"] != "tag"]))
        sheet = R.render_board_sheet(b, "layers")
        for n, l in enumerate(lays):
            self.assertIn(f"{n + 1}. {l['title']}", sheet)
        self.assertIn("Всё вместе", sheet)
        one = R.render_board_sheet(b, "layer:2")       # провода бледно, резисторы ярко, остального нет
        self.assertEqual(one.count('opacity="0.22"'), len(lays[0]["parts"]))
        self.assertLess(len(one), len(R.render_board_sheet(b, f"layer:{len(lays) + 1}")))
        self.assertIn("1. Микросхемы", R.render_board_sheet(b, "classic"))


class TestWideEsp(unittest.TestCase):
    def test_wide_preset(self):
        p = {"id": "E", "kind": "esp32", "preset": "esp32_devkit_30w", "pin1": "b3"}
        legs = dict(M.part_legs(p))
        self.assertEqual(legs["EN"], "b3")
        self.assertEqual(legs["VIN"], "b17")
        self.assertEqual(legs["IO23"], "j3")       # через 8 столбцов
        self.assertEqual(dict(M.part_legs({**p, "right_col": "i"}))["IO23"], "i3")
        with self.assertRaises(M.ProjectError):
            M.part_legs({**p, "pin1": "d3"})
        b = M.normalize_board({"id": "e", "rows": 20, "parts": [p], "ports": []})
        svg = R.render_board_interactive(b, {})
        self.assertIn(">D13<", svg)
        self.assertIn(">VN<", svg)


if __name__ == "__main__":
    unittest.main()

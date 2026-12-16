"""Командная строка: python3 tools/breadboard/bb.py <команда> ...

  serve     [-d DIR] [--port 8765] [--open]       сайт-редактор на localhost
            (bb.py -d DIR без команды — то же, что serve -d DIR)
  render    FILE [-o OUT]                          макетка -> лист сборки (4 панели + спецификация);
                                                   схема   -> общий вид всех экземпляров
            --instance P1 [P2 ...]                 схема: лист сборки макетки этого экземпляра
                                                   (одно имя) или общий вид только этих экземпляров
            --all                                  схема: листы всех макеток + общий вид в папку OUT
            --panels classic|single                4 панели или одна «всё вместе»
  validate  FILE                                   проверить макетку или схему
  netlist   FILE [--spice] [-o OUT]                цепи (JSON) или SPICE-нетлист
"""
from __future__ import annotations

import argparse
import os
import json
import sys
from pathlib import Path

from . import model as M
from . import render as R

HERE = Path(__file__).resolve().parent.parent


def _write(out, text):
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text, encoding="utf-8")
        print(f"записано: {out}")
    else:
        sys.stdout.write(text)


def _stem(path):
    n = Path(path).name
    for suf in (".schematic.json", ".board.json", ".json"):
        if n.endswith(suf):
            return n[: -len(suf)]
    return Path(path).stem


def cmd_render(a) -> int:
    s, boards, kind = M.load_any(a.file)
    stem = _stem(a.file)
    if kind == "board":
        b = next(iter(boards.values()))
        _write(a.output or f"{stem}.svg", R.render_board_sheet(b, panels=a.panels))
        return 0
    if a.all:
        outdir = Path(a.output or f"{stem}_svg")
        done = set()
        for ref, b in boards.items():
            if ref not in done:
                done.add(ref)
                _write(str(outdir / f"{_stem(ref)}.svg"), R.render_board_sheet(b, panels=a.panels))
        _write(str(outdir / f"{stem}_schematic.svg"), R.render_schematic(s, boards))
        return 0
    if a.instance:
        if len(a.instance) == 1:
            inst = M.find_instance(s, a.instance[0])
            if inst is None:
                print(f"нет экземпляра {a.instance[0]}; есть: {[i['id'] for i in s['instances']]}", file=sys.stderr)
                return 2
            _write(a.output or f"{stem}_{inst['id']}.svg",
                   R.render_board_sheet(M.board_of(inst, boards), panels=a.panels))
        else:
            _write(a.output or f"{stem}_{'_'.join(a.instance)}.svg", R.render_schematic(s, boards, only=a.instance))
        return 0
    _write(a.output or f"{stem}_schematic.svg", R.render_schematic(s, boards))
    return 0


def cmd_validate(a) -> int:
    s, boards, _ = M.load_any(a.file)
    rep = M.validate_schematic(s, boards)
    for e in rep.errors:
        print("ОШИБКА:", e)
    for w in rep.warnings:
        print("внимание:", w)
    print("OK" if rep.ok else f"ошибок: {len(rep.errors)}")
    return 0 if rep.ok else 1


def cmd_netlist(a) -> int:
    s, boards, _ = M.load_any(a.file)
    if a.spice:
        _write(a.output, M.to_spice(s, boards))
    else:
        nl = M.netlist(s, boards)
        _write(a.output, json.dumps({"nets": nl["nets"], "parts": nl["parts"]}, ensure_ascii=False, indent=1) + "\n")
    return 0


DEFAULT_DIR = HERE / "projects"


def projects_dir(a) -> Path:
    """Папка проектов: -d у команды, иначе -d перед командой, иначе $BB_PROJECTS, иначе projects/."""
    d = getattr(a, "dir", None) or getattr(a, "gdir", None) or os.environ.get("BB_PROJECTS") or DEFAULT_DIR
    return Path(d).expanduser().resolve()


def cmd_serve(a) -> int:
    from .server import serve
    serve(projects_dir(a), port=getattr(a, "port", 8765), open_browser=getattr(a, "open", False))
    return 0


def cmd_examples(a) -> int:
    """Список примеров или копия выбранных (или всех) в папку проектов."""
    from .server import EXAMPLES_DIR, EX, State, copy_example
    files = sorted(p.relative_to(EXAMPLES_DIR).as_posix() for p in EXAMPLES_DIR.rglob("*.json"))
    if not a.copy:
        print(f"Примеры ({EXAMPLES_DIR}):")
        for f in files:
            print("  " + f)
        print("Скопировать в свои проекты: bb.py examples --copy all  (или имя файла)")
        return 0
    d = projects_dir(a)
    d.mkdir(parents=True, exist_ok=True)
    st = State(d)
    want = []
    for f in a.copy:
        f = f[len(EX):] if f.startswith(EX) else f
        if f == "all":
            want += [x for x in files if x.endswith(".schematic.json")]
        elif f in files:
            want.append(f)
        else:
            print(f"нет такого примера: {f}", file=sys.stderr)
            return 1
    for f in dict.fromkeys(want):
        r = copy_example(st, EX + f)
        print(f"{f} -> {r['path']}" + ("" if r["copied"] else "  (такая копия уже есть)"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="bb.py", description="Макетки p-bit: файлы макеток и схем → SVG, редактор, нетлист.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("-d", "--dir", dest="gdir", metavar="ПАПКА",
                    help="папка проектов (по умолчанию tools/breadboard/projects); без команды — запустить редактор")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="сайт-редактор на localhost")
    s.add_argument("-d", "--dir", metavar="ПАПКА", help="папка с макетками и схемами (по умолчанию projects/)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--open", action="store_true", help="открыть браузер")
    s.set_defaults(fn=cmd_serve)
    e = sub.add_parser("examples", help="примеры из репозитория: список или копия в свои проекты")
    e.add_argument("--copy", nargs="+", metavar="ФАЙЛ", help="что скопировать (all — все схемы с их макетками)")
    e.add_argument("-d", "--dir", metavar="ПАПКА", help="папка проектов (по умолчанию projects/)")
    e.set_defaults(fn=cmd_examples)
    r = sub.add_parser("render", help="SVG макетки или схемы")
    r.add_argument("file")
    r.add_argument("--instance", nargs="+")
    r.add_argument("--all", action="store_true")
    r.add_argument("--panels", choices=["classic", "single"], default="classic")
    r.add_argument("-o", "--output")
    r.set_defaults(fn=cmd_render)
    v = sub.add_parser("validate", help="проверить файл")
    v.add_argument("file")
    v.set_defaults(fn=cmd_validate)
    n = sub.add_parser("netlist", help="электрические цепи / SPICE")
    n.add_argument("file")
    n.add_argument("--spice", action="store_true")
    n.add_argument("-o", "--output")
    n.set_defaults(fn=cmd_netlist)
    from .sim.cli import add_commands  # симуляция: sim, sim-serial, sim-params (нужен numpy)
    add_commands(sub)
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    if not a.cmd:  # bb.py  или  bb.py -d ПАПКА  — просто открыть редактор
        a.fn = cmd_serve
    try:
        return a.fn(a)
    except M.ProjectError as e:
        print("ОШИБКА:", e, file=sys.stderr)
        return 1

#!/usr/bin/env python3
"""MCP-сервер макеток p-bit (stdio). Подключение и список инструментов: README.md рядом.

    python3 tools/breadboard/mcp/server.py [--dir ПАПКА_ПРОЕКТОВ] [--bb-home tools/breadboard]

Папку проектов можно задать и переменной BB_PROJECTS, путь к tools/breadboard — BB_HOME.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bbmcp import __version__  # noqa: E402
from bbmcp import tools as T  # noqa: E402
from bbmcp.protocol import Server  # noqa: E402

INSTRUCTIONS = (
    "Сервер правит макетки p-bit (*.board.json) и схемы из них (*.schematic.json) в папке проектов "
    "редактора tools/breadboard. Перед первой правкой вызовите bb_guide: там раскладка отверстий, виды "
    "деталей, выводы ESP32, выходы и связи. Разводку смотрите через bb_board_map и bb_inspect_net, "
    "проверяйте bb_validate, картинку — bb_render(preview=true). Каждая правка сразу пишется в файл; "
    "bb_undo откатывает."
)


def build(projects_dir: Path, bb_home: Path) -> Server:
    bb_home = T.load_bbkit(bb_home)
    store = T.Store(projects_dir, bb_home / "examples")
    srv = Server("pbit-breadboard", __version__, INSTRUCTIONS)
    T.register(srv, store, bb_home)
    return srv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bb-home", default=os.environ.get("BB_HOME") or str(T.DEFAULT_BB_HOME),
                    help="папка tools/breadboard (где лежит bbkit)")
    ap.add_argument("--dir", default=os.environ.get("BB_PROJECTS"),
                    help="папка проектов (по умолчанию tools/breadboard/projects)")
    a = ap.parse_args(argv)
    bb_home = Path(a.bb_home).expanduser()
    projects = Path(a.dir).expanduser() if a.dir else bb_home / "projects"
    srv = build(projects, bb_home)
    print(f"pbit-breadboard MCP {__version__}: проекты {projects.resolve()}, bbkit {bb_home.resolve()}",
          file=sys.stderr)
    srv.run_stdio()
    return 0


if __name__ == "__main__":
    sys.exit(main())

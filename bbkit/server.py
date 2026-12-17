"""Локальный сайт-редактор макеток и схем: http://127.0.0.1:8765

Только стандартная библиотека Python. Сервер слушает 127.0.0.1 и читает/пишет JSON
только внутри папки проектов.

Расширение: другие модули (например, симуляция) могут добавить свои адреса через
register_get("/api/sim/", fn) / register_post("/api/sim/", fn); fn(handler, path, query_or_body)
возвращает объект для JSON-ответа или (code, bytes, content_type).
"""
from __future__ import annotations

import json
import mimetypes
import os
import shutil
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlparse

from . import model as M
from . import render as R

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

EXTRA_GET: dict = {}
EXTRA_POST: dict = {}


def register_get(prefix: str, fn):
    EXTRA_GET[prefix] = fn


def register_post(prefix: str, fn):
    EXTRA_POST[prefix] = fn


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
EX = "@examples/"  # примеры из репозитория видны в редакторе под этим префиксом, только для чтения


def is_example(rel: str) -> bool:
    return str(rel).startswith(EX)


class State:
    def __init__(self, projects_dir: Path):
        self.dir = projects_dir.resolve()
        self.lock = threading.Lock()

    def safe(self, rel: str, write: bool = False) -> Path:
        rel = str(rel)
        root = self.dir
        if is_example(rel):
            if write:
                raise PermissionError("примеры только для чтения — нажмите «Копировать в мои проекты»")
            root, rel = EXAMPLES_DIR.resolve(), rel[len(EX):]
        p = (root / rel).resolve()
        if p != root and root not in p.parents:
            raise PermissionError("путь вне папки проектов")
        return p

    def rel(self, p: Path) -> str:
        """Обратно: путь для редактора (примеры — с префиксом @examples/)."""
        ex = EXAMPLES_DIR.resolve()
        if p == ex or ex in p.parents:
            return EX + p.relative_to(ex).as_posix()
        return p.relative_to(self.dir).as_posix()


def _same_json(a: Path, b: Path) -> bool:
    try:
        return json.loads(a.read_text(encoding="utf-8")) == json.loads(b.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False


def copy_example(state: "State", rel: str, to_dir: str = "") -> dict:
    """Копирует пример в папку проектов, ничего не перезаписывая.
    Схема уезжает в свою папку <имя>/ вместе с макетками, на которые ссылается;
    одиночная макетка — в <to_dir>/boards/ (to_dir — папка схемы, куда её добавляют). Если такая же копия уже есть — она и возвращается."""
    if not is_example(rel):
        raise ValueError("это не пример")
    src = state.safe(rel)
    ex_root = EXAMPLES_DIR.resolve()
    data = json.loads(src.read_text(encoding="utf-8"))
    kind = M.file_kind(data)
    if kind == "schematic":
        files = [src]
        for i in M.normalize_schematic(data).get("instances", []):
            ref = i.get("board")
            if isinstance(ref, str) and ref != "_self":
                bp = (src.parent / ref).resolve()
                if bp.is_file() and ex_root in bp.parents and bp not in files:
                    files.append(bp)
        stem = src.name.split(".")[0]
        base_dir = src.parent  # структура относительно папки схемы сохраняется
        for n in range(1, 100):
            dest_dir = state.dir / (stem if n == 1 else f"{stem}_{n}")
            pairs = [(f, dest_dir / f.relative_to(base_dir)) for f in files if base_dir in f.parents]
            if not dest_dir.exists() or all(d.is_file() and _same_json(f, d) for f, d in pairs):
                break
        else:
            raise ValueError("не нашлось свободного имени папки")
        main = dest_dir / src.relative_to(base_dir)
    elif kind == "board":
        stem = src.name[: -len(".board.json")] if src.name.endswith(".board.json") else src.stem
        for n in range(1, 100):
            main = state.safe(to_dir, write=True) / "boards" / (f"{stem}.board.json" if n == 1 else f"{stem}_{n}.board.json")
            if not main.exists() or _same_json(src, main):
                break
        else:
            raise ValueError("не нашлось свободного имени файла")
        pairs = [(src, main)]
    else:
        raise M.ProjectError("это не макетка и не схема")
    copied = []
    with state.lock:
        for f, d in pairs:
            if d.exists():
                continue  # такая же копия уже есть
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, d)
            copied.append(d.relative_to(state.dir).as_posix())
    return {"path": main.relative_to(state.dir).as_posix(), "copied": copied, "kind": kind}


def _suffix(name: str) -> str:
    for suf in (".board.json", ".schematic.json", ".json"):
        if name.endswith(suf):
            return suf
    return ""


def _relref(from_dir: Path, target: Path) -> str:
    return Path(os.path.relpath(target, from_dir)).as_posix()


def _write_json(p: Path, d: dict):
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(p)


def _own_schematics(state: "State") -> list:
    """Все схемы своей папки проектов: [(путь, данные)] (примеры не трогаем)."""
    ex = EXAMPLES_DIR.resolve()
    out = []
    for sp in sorted(state.dir.rglob("*.json")):
        if ex in sp.parents or not sp.is_file() or any(x.startswith(".") for x in sp.relative_to(state.dir).parts):
            continue
        try:
            sd = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if M.file_kind(sd) == "schematic":
            out.append((sp.resolve(), sd))
    return out


def rename_file(state: "State", frm: str, to: str) -> dict:
    """Переименовывает или переносит файл (макетку/схему) или целую папку внутри папки проектов.
    Ссылки instance.board во всех схемах обновляются: и на перенесённые макетки, и у перенесённых схем
    (их относительные пути пересчитываются от нового места). Ничего не перезаписывает."""
    frm, to = str(frm).strip().strip("/"), str(to).strip().strip("/")
    if not frm or not to:
        raise ValueError("не задано имя")
    if is_example(frm) or is_example(to):
        raise PermissionError("примеры переименовать нельзя — сначала скопируйте в свои проекты")
    src = state.safe(frm, write=True)
    if src == state.dir:
        raise ValueError("нельзя переносить саму папку проектов")
    is_dir = src.is_dir()
    if not is_dir and not src.is_file():
        raise ValueError(f"нет такого файла или папки: {frm}")
    kind = "dir"
    if not is_dir:
        suf = _suffix(src.name)
        if suf and not to.endswith(".json"):
            to += suf
        elif not to.endswith(".json"):
            to += ".json"
        kind = M.file_kind(json.loads(src.read_text(encoding="utf-8")))
        if kind not in ("board", "schematic"):
            raise M.ProjectError("переименовывать можно только макетку или схему")
    dst = state.safe(to, write=True)
    if dst == src:
        return {"path": state.rel(src), "from": frm, "kind": kind, "updated": [], "moved": False}
    if dst.exists():
        raise ValueError(f"уже есть: {state.rel(dst)}")
    if is_dir and src in dst.parents:
        raise ValueError("папку нельзя перенести внутрь неё самой")

    def moved(p: Path) -> Path:
        return dst / p.relative_to(src) if (p == src or src in p.parents) else p

    updated = []
    with state.lock:
        schems = _own_schematics(state)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        for old_sp, sd in schems:
            new_sp = moved(old_sp)
            changed = False
            for i in sd.get("instances", []) or []:
                ref = i.get("board")
                if not isinstance(ref, str) or ref == "_self":
                    continue
                t_old = (old_sp.parent / ref).resolve()
                t_new = moved(t_old)
                if t_new == t_old and new_sp == old_sp:
                    continue
                nref = _relref(new_sp.parent, t_new)
                if nref != ref:
                    i["board"] = nref
                    changed = True
            if changed:
                _write_json(new_sp, sd)
                if is_dir or new_sp != dst:
                    updated.append(state.rel(new_sp))
    return {"path": state.rel(dst), "from": frm, "kind": kind, "updated": updated, "moved": dst.parent != src.parent}


def make_dir(state: "State", rel: str) -> dict:
    rel = str(rel).strip().strip("/")
    if not rel:
        raise ValueError("не задано имя папки")
    p = state.safe(rel, write=True)
    if p.exists():
        raise ValueError(f"уже есть: {state.rel(p)}")
    p.mkdir(parents=True)
    return {"path": state.rel(p)}


def remove_dir(state: "State", rel: str) -> dict:
    """Удаляет только пустую папку ."""
    p = state.safe(str(rel).strip().strip("/"), write=True)
    if p == state.dir or not p.is_dir():
        raise ValueError("нет такой папки")
    if any(p.iterdir()):
        raise ValueError("папка не пустая — сначала перенесите или удалите файлы")
    p.rmdir()
    return {"removed": state.rel(p)}


def list_dirs(state: "State") -> list:
    """Свои папки (для дерева в редакторе), включая пустые."""
    ex = EXAMPLES_DIR.resolve()
    out = []
    for d in sorted(state.dir.rglob("*")):
        if not d.is_dir() or ex == d or ex in d.parents:
            continue
        parts = d.relative_to(state.dir).parts
        if any(x.startswith((".", "__")) for x in parts):
            continue
        out.append("/".join(parts))
    return out


def _ctx(body: dict):
    """Из запроса -> (схема, {ссылка: макетка}). Принимает {schematic, boards} или {board}."""
    if body.get("board") is not None and body.get("schematic") is None:
        b = M.normalize_board(body["board"])
        return M.single_board_schematic(b)
    s = M.normalize_schematic(body.get("schematic") or {})
    boards = {k: M.normalize_board(v) for k, v in (body.get("boards") or {}).items()}
    return s, boards


def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pbit-breadboard/2"

        def log_message(self, fmt, *args):
            if args and isinstance(args[0], str) and args[0].startswith(("POST /api/render", "GET /api/files")):
                return
            super().log_message(fmt, *args)

        def _send(self, code, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _err(self, msg, code=400):
            self._json({"error": msg}, code)

        def _reply(self, res):
            if isinstance(res, tuple):
                return self._send(*res)
            return self._json(res)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 50_000_000:
                raise ValueError("слишком большой запрос")
            return json.loads((self.rfile.read(n) if n else b"{}").decode("utf-8"))

        # ------------------------------------------------ GET
        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                for prefix, fn in EXTRA_GET.items():
                    if u.path.startswith(prefix):
                        return self._reply(fn(self, u.path, q))
                if u.path in ("/", "/index.html"):
                    return self._static("index.html")
                if u.path.startswith("/static/"):
                    return self._static(u.path[len("/static/"):])
                if u.path == "/api/library":
                    return self._json({"kinds": M.PART_KINDS, "presets": M.MODULE_PRESETS,
                                       "pin_names": M.DEFAULT_PIN_NAMES, "port_dirs": M.PORT_DIRS,
                                       "block_shapes": M.BLOCK_SHAPES,
                                       "assembly_layers": [{"key": k, "title": t, "kinds": list(ks)} for k, t, ks in M.ASSEMBLY_LAYERS],
                                       "board_format": M.BOARD_FORMAT, "schematic_format": M.SCHEMATIC_FORMAT,
                                       "dir": str(state.dir)})
                if u.path == "/api/files":
                    return self._json({"dir": str(state.dir), "files": self._list_files(), "dirs": list_dirs(state)})
                if u.path == "/api/file":
                    return self._json(self._read_file(q.get("path", "")))
                return self._err("нет такого адреса", 404)
            except (PermissionError, FileNotFoundError, M.ProjectError, ValueError) as e:
                return self._err(str(e))

        def _list_files(self):
            ex = EXAMPLES_DIR.resolve()
            files = [(state.dir, p) for p in sorted(state.dir.rglob("*.json")) if ex not in p.parents]
            if ex.is_dir() and ex != state.dir:  # примеры показываются отдельным разделом
                files += [(ex, p) for p in sorted(ex.rglob("*.json"))]
            out = []
            for root, p in files:
                rel = p.relative_to(root)
                if any(x.startswith(".") for x in rel.parts) or not p.is_file():
                    continue
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                kind = M.file_kind(data)
                if kind == "unknown":
                    continue
                out.append({"path": state.rel(p), "kind": kind, "example": root == ex,
                            "title": data.get("name") or data.get("title") or data.get("id") or ""})
            return out

        def _read_file(self, rel: str):
            p = state.safe(rel)
            data = json.loads(p.read_text(encoding="utf-8"))
            kind = M.file_kind(data)
            if kind == "schematic":
                s = M.normalize_schematic(data)
                boards, errors = M.resolve_boards(s, p.parent)
                return {"path": state.rel(p), "kind": kind, "data": s, "boards": boards, "errors": errors,
                        "example": is_example(state.rel(p))}
            if kind == "board":
                return {"path": state.rel(p), "kind": kind, "data": M.normalize_board(data),
                        "example": is_example(state.rel(p))}
            raise M.ProjectError("это не файл макетки и не файл схемы")

        def _static(self, name: str):
            p = (WEB_DIR / name).resolve()
            if WEB_DIR not in p.parents or not p.is_file():
                return self._err("нет файла", 404)
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._send(200, p.read_bytes(), ctype)

        # ------------------------------------------------ POST
        def do_POST(self):
            u = urlparse(self.path)
            try:
                body = self._body()
                for prefix, fn in EXTRA_POST.items():
                    if u.path.startswith(prefix):
                        return self._reply(fn(self, u.path, body))
                if u.path == "/api/render":
                    return self._render(body)
                if u.path == "/api/validate":
                    s, boards = _ctx(body)
                    return self._json(M.validate_schematic(s, boards).as_dict())
                if u.path == "/api/netlist":
                    s, boards = _ctx(body)
                    nl = M.netlist(s, boards)
                    return self._json({"nets": nl["nets"], "parts": nl["parts"], "hole_net": nl["hole_net"]})
                if u.path == "/api/spice":
                    s, boards = _ctx(body)
                    return self._send(200, M.to_spice(s, boards).encode("utf-8"), "text/plain; charset=utf-8")
                if u.path == "/api/file":
                    return self._json(self._save(body))
                if u.path == "/api/mkdir":
                    return self._json(make_dir(state, body.get("path", "")))
                if u.path == "/api/rmdir":
                    return self._json(remove_dir(state, body.get("path", "")))
                if u.path == "/api/rename":
                    return self._json(rename_file(state, body.get("from", ""), body.get("to", "")))
                if u.path == "/api/examples/copy":
                    return self._json(copy_example(state, str(body.get("path", "")), str(body.get("dir", ""))))
                if u.path == "/api/dir":
                    d = Path(str(body.get("dir", ""))).expanduser().resolve()
                    if not d.is_dir():
                        return self._err(f"нет такой папки: {d}")
                    state.dir = d
                    return self._json({"dir": str(d)})
                return self._err("нет такого адреса", 404)
            except (PermissionError, KeyError, ValueError, TypeError, M.ProjectError) as e:
                return self._err(f"{type(e).__name__}: {e}")

        def _save(self, body):
            rel = str(body.get("path", "")).strip()
            if not rel:
                raise ValueError("не задано имя файла")
            if not rel.endswith(".json"):
                rel += ".json"
            data = body.get("data")
            kind = M.file_kind(data)
            if kind == "schematic":
                data = M.normalize_schematic(data)
            elif kind == "board":
                data = M.normalize_board(data)
            else:
                raise M.ProjectError("сохранять можно только макетку или схему")
            p = state.safe(rel, write=True)
            with state.lock:
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(p.name + ".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
                tmp.replace(p)
            return {"saved": p.relative_to(state.dir).as_posix(), "kind": kind}

        def _render(self, body):
            mode = body.get("mode", "schematic")
            if mode == "block":  # превью блока из настроек макетки
                b = M.normalize_board(body["board"])
                return self._json({"svg": R.render_block_preview(b, view=body.get("view", "all"))})
            if mode in ("sheet", "board"):
                b = M.normalize_board(body["board"])
                s, boards = M.single_board_schematic(b)
                rep = M.validate_schematic(s, boards)
                rot = int(body.get("rotation", b.get("orientation", 0)) or 0)
                if mode == "sheet":
                    svg = R.render_board_sheet(b, panels=body.get("panels", "classic"), rotation=rot)
                else:
                    svg = R.render_board_interactive(b, M.netlist(s, boards)["hole_net"], rotation=rot)
                return self._json({"svg": svg, "report": rep.as_dict()})
            s, boards = _ctx(body)
            rep = M.validate_schematic(s, boards)
            nl = M.netlist(s, boards)
            svg = R.render_schematic(s, boards, interactive=bool(body.get("interactive")),
                                     hole_net=nl["hole_net"], only=body.get("only"))
            return self._json({"svg": svg, "report": rep.as_dict()})

    return Handler


def rel_join(base_file: str, ref: str) -> str:
    """Путь ссылки на макетку относительно папки проектов: 'a/x.schematic.json' + 'boards/b.json'."""
    return str(PurePosixPath(base_file).parent / ref)


def serve(projects_dir: Path, port: int = 8765, open_browser: bool = False, host: str = "127.0.0.1"):
    projects_dir.mkdir(parents=True, exist_ok=True)
    state = State(projects_dir)
    from .sim import api as sim_api  # адреса /api/sim/* (физическая симуляция)
    sim_api.register()
    httpd = ThreadingHTTPServer((host, port), make_handler(state))
    url = f"http://{host}:{port}/"
    print(f"Редактор макеток: {url}   (папка проектов: {state.dir})")
    print("Остановить: Ctrl+C")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nостановлен")
    finally:
        httpd.server_close()

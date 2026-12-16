"""Адреса /api/sim/* для сайта-редактора. Подключается одной строкой в server.serve():

    from .sim import api; api.register()

numpy импортируется лениво: если его нет, редактор работает, а симуляция отвечает понятной ошибкой.
"""
from __future__ import annotations

import math
import os
import secrets
import threading

_state = {"run": None, "stand": None, "terms": {}, "tid": 0, "ws": None, "wss": {}}
TOKEN = secrets.token_hex(16)   # терминал выполняет команды: только со страницы этого сервера
_lock = threading.RLock()
MAX_STEPS = 200_000          # столько шагов записываем без прореживания


def _need_numpy():
    try:
        import numpy  # noqa: F401
    except ImportError:
        raise ValueError("для симуляции нужен numpy: pip install numpy")


def _check_local(handler, token=True, q=None):
    """Терминал = выполнение команд. Защита от чужих страниц: Host только локальный (DNS rebinding),
    и секретный заголовок X-BB-Token, который чужой сайт не может ни прочитать, ни подставить (CSRF)."""
    host = (handler.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise PermissionError("терминал доступен только по адресу 127.0.0.1")
    given = handler.headers.get("X-BB-Token") or (q or {}).get("t") or ""
    if token and not secrets.compare_digest(given, TOKEN):
        raise PermissionError("неверный ключ терминала, обновите страницу")


def _term_get(handler, path, q):
    if path == "/api/sim/term/token":
        _check_local(handler, token=False)
        if handler.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
            raise PermissionError("ключ выдаётся только своей странице")
        return {"token": TOKEN}
    _check_local(handler)
    if path == "/api/sim/term/ls":         # выбор папки проекта: браузер не отдаёт полный путь, листаем тут
        from pathlib import Path
        d = Path(q.get("path") or "~").expanduser().resolve()
        if not d.is_dir():
            raise ValueError(f"нет такой папки: {d}")
        dirs = []
        try:
            for x in sorted(d.iterdir(), key=lambda x: x.name.lower()):
                if x.name.startswith(".") or not x.is_dir():
                    continue
                dirs.append(x.name)
        except PermissionError:
            pass
        marks = [m for m in ("pyproject.toml", "setup.py", "requirements.txt", "platformio.ini", "Makefile", ".git")
                 if (d / m).exists()]
        return {"path": str(d), "parent": str(d.parent) if d.parent != d else None, "dirs": dirs[:500], "marks": marks}
    if path == "/api/sim/term/list":
        return {"terms": [_term_info(t) for t in _state["terms"].values()]}
    if path == "/api/sim/term/read":
        t = _state["terms"].get(int(q.get("id") or 0))
        if not t:
            return {"running": False}
        return {"running": True, **t.read(int(q.get("pos") or 0))}
    raise ValueError("нет такого адреса терминала")


def _term_info(t) -> dict:
    return {"id": t.id, "kind": "real" if t.real else "sim", "alive": t.proc.poll() is None, "cwd": t.cwd,
            "port": t.port, "project": str(t.ws.src) if t.ws is not None else None}


def _workspace(cwd: str):
    """Среда проекта (одна на папку): при каждом новом терминале подтягивает изменения из проекта."""
    from pathlib import Path
    from .workspace import Workspace, MirrorDaemon
    key = str(Path(cwd).expanduser().resolve())
    if key not in _state["wss"]:
        ws = Workspace(cwd)
        _state["wss"][key] = (ws, MirrorDaemon(ws))
    ws = _state["wss"][key][0]
    _state["ws"] = ws
    return ws


def _watch_real(t):
    """Терминал настоящей установки: раз в 3 с замечать новое в папке проекта и показывать в среде (ИМЯ@real)."""
    import time
    ws = t.ws
    before = ws.snapshot()
    while t.proc.poll() is None and not getattr(t, "closed", False):
        time.sleep(3)
        try:
            after = ws.snapshot()
            if after != before:
                res = ws.adopt_real_changes(before, after)
                if res["added_mounts"]:
                    msg = "\r\n[среда] новые папки видны в симуляции: " + "; ".join(res["added_mounts"]) + "\r\n"
                    with t.lock:
                        t.buf += msg.encode()
                before = after
        except Exception as e:  # noqa: BLE001
            ws._say(f"real: {type(e).__name__}: {e}")


def _term_post(handler, path, body):
    from . import term
    _check_local(handler)
    with _lock:
        if path == "/api/sim/term/start":
            cwd = (body.get("cwd") or "").strip()
            if not cwd:
                raise ValueError("укажите папку проекта")
            real = body.get("kind") == "real"
            port = None
            if not real:
                if body.get("stand", True) and _state["stand"] is None and (body.get("schematic") or body.get("board")):
                    handle_post(handler, "/api/sim/stand/start", body)
                if _state["stand"]:
                    port = _state["stand"].port.path
            ws, note = None, ""
            if body.get("env", True):
                from .workspace import _sync_text
                ws = _workspace(cwd)
                if not real:
                    note = _sync_text(ws.sync_from_project())
                else:
                    ws.ensure_mounts_file()
                    ws.ensure_links()
            _state["tid"] += 1
            t = term.Terminal(cwd, port, ws, real=real, tid=_state["tid"])
            _state["terms"][t.id] = t
            if port and _state["stand"]:
                ws_ = _state["stand"].run.c.warnings
                if ws_:
                    note = (note + "\n" if note else "") + "\n".join("⚠ " + w for w in ws_)
            if note:
                with t.lock:
                    t.buf[:0] = (note.replace("\n", "\r\n") + "\r\n").encode()
            if real and ws is not None:
                threading.Thread(target=_watch_real, args=(t,), daemon=True, name="bb-real-watch").start()
            return {"running": True, **t.read(0)}
        t = _state["terms"].get(int(body.get("id") or 0))
        if path == "/api/sim/term/stop":
            if t:
                t.closed = True
                t.close()
                _state["terms"].pop(t.id, None)
            return {"running": False, "terms": [_term_info(x) for x in _state["terms"].values()]}
        if not t:
            raise ValueError("нет такого терминала (закрыт?)")
        if path == "/api/sim/term/complete":
            return t.complete(str(body.get("line", "")))
        if path == "/api/sim/term/write":
            t.write(str(body.get("data", "")))
            return {"ok": True}
        if path == "/api/sim/term/signal":
            name = body.get("name", "int")
            if name not in ("int", "term", "kill"):
                raise ValueError("сигнал: int, term или kill")
            t.signal(name)
            return {"ok": True}
    raise ValueError("нет такого адреса терминала")


def _stop_env():
    for ws, daemon in _state["wss"].values():
        daemon.stop()
    _state["wss"].clear()


def _ws():
    ws = _state.get("ws")
    if ws is None:
        raise ValueError("среда не открыта: откройте папку проекта на вкладке «Терминал»")
    return ws


def _env_get(handler, path, q):
    _check_local(handler, q=q)
    ws = _ws()
    if path == "/api/sim/env/info":
        return ws.info()
    if path == "/api/sim/env/runs":
        return {"runs": ws.runs()}
    if path == "/api/sim/env/compare":
        return ws.compare(q.get("a", ""), q.get("b", ""))
    if path == "/api/sim/env/file":        # картинки прогонов для вкладки «Сравнение»
        import mimetypes
        from pathlib import Path
        p = ws.env_path(q.get("path", ""))
        real = Path(os.path.realpath(p))
        if not (ws._inside(real, Path(os.path.realpath(ws.root))) or ws._inside(real, ws.src)):
            raise PermissionError("файл вне среды и проекта")
        if not real.is_file() or real.stat().st_size > 50_000_000:
            raise ValueError("нет такого файла")
        ctype = mimetypes.guess_type(real.name)[0] or "application/octet-stream"
        if ctype not in ("image/png", "image/jpeg", "image/svg+xml", "text/plain", "text/markdown", "application/json"):
            ctype = "text/plain; charset=utf-8"
        return (200, real.read_bytes(), ctype)
    raise ValueError("нет такого адреса среды")


def _env_post(handler, path, body):
    from .workspace import Mount, _sync_text
    _check_local(handler)
    ws = _ws()
    if path == "/api/sim/env/sync":
        st = ws.sync_from_project()
        return {"text": _sync_text(st), **ws.info()}
    if path == "/api/sim/env/mount":
        env_rel = ws.rel_env(ws.env_path(body.get("env", "")))
        (ws.root / env_rel).mkdir(parents=True, exist_ok=True)
        ws.add_mount(Mount("out", env_rel, str(body.get("proj", "")).strip() or env_rel))
        ws.push_mirrors()
        return ws.info()
    if path == "/api/sim/env/unmount":
        ws.remove_mount(str(body.get("env", "")))
        return ws.info()
    if path == "/api/sim/env/export":
        n, dp = ws.export(str(body.get("env", "")), str(body.get("out", "")))
        return {"files": n, "to": str(dp)}
    raise ValueError("нет такого адреса среды")


def handle_get(handler, path, q):
    if path.startswith("/api/sim/term/"):
        return _term_get(handler, path, q)
    if path.startswith("/api/sim/env/"):
        return _env_get(handler, path, q)
    _need_numpy()
    from . import models
    if path == "/api/sim/schema":
        return models.schema()
    if path == "/api/sim/stand":
        st = _state["stand"]
        return {"running": bool(st), **(st.status() if st else {})}
    if path == "/api/sim/stand/window":
        st = _state["stand"]
        return (st.v.last_window if st else None) or {}
    raise ValueError("нет такого адреса симуляции")


def handle_post(handler, path, body):
    if path.startswith("/api/sim/term/"):
        return _term_post(handler, path, body)
    if path.startswith("/api/sim/env/"):
        return _env_post(handler, path, body)
    _need_numpy()
    from . import adapt
    from .session import Run, Stand
    with _lock:
        if path == "/api/sim/run":
            s, boards = adapt.from_request(body)
            run = Run(s, boards, dac=body.get("dac"), sim_over=body.get("sim"))
            t = max(1e-5, float(body.get("t_ms", 5)) / 1000)
            steps = t / run.c.engine.dt
            every = max(1, int(math.ceil(steps / MAX_STEPS)))
            run.simulate(t, every=every)
            _state["run"] = run
            return run.describe()
        if path == "/api/sim/probe":
            run = _state["run"]
            if run is None:
                raise ValueError("сначала запустите симуляцию")
            return {"traces": run.traces(body.get("items", []), int(body.get("max_points", 2000)),
                                         bool(body.get("spectrum")))}
        if path == "/api/sim/stand/start":
            if _state["stand"]:
                _state["stand"].close()
                _state["stand"] = None
            s, boards = adapt.from_request(body)
            run = Run(s, boards, sim_over=body.get("sim"))
            st = Stand(run, body.get("esp"), link=body.get("link") or "/tmp/ttyPBIT")
            _state["stand"] = st
            _state["run"] = run
            return st.status()
        if path == "/api/sim/stand/stop":
            if _state["stand"]:
                _state["stand"].close()
            _state["stand"] = None
            return {"running": False}
        if path == "/api/sim/stand/snapshot":
            st = _state["stand"]
            if not st:
                raise ValueError("виртуальный стенд не запущен")
            st.snapshot(max(1e-5, float(body.get("t_ms", 2)) / 1000))
            return st.run.describe()
    raise ValueError("нет такого адреса симуляции")


def _safe(fn):
    def wrapped(handler, path, arg):
        try:
            return fn(handler, path, arg)
        except (ValueError, PermissionError):
            raise
        except Exception as e:  # всё прочее — тоже понятной ошибкой в браузер, а не обрывом соединения
            import traceback
            traceback.print_exc()
            raise ValueError(f"{type(e).__name__}: {e}") from e
    return wrapped


def _shutdown():
    _stop_env()
    for t in list(_state["terms"].values()):
        t.close()


def register():
    import atexit
    from .. import server
    atexit.register(_shutdown)
    server.register_get("/api/sim/", _safe(handle_get))
    server.register_post("/api/sim/", _safe(handle_post))

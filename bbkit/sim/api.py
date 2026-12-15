"""Адреса /api/sim/* для сайта-редактора. Подключается одной строкой в server.serve():

    from .sim import api; api.register()

numpy импортируется лениво: если его нет, редактор работает, а симуляция отвечает понятной ошибкой.
"""
from __future__ import annotations

import math
import secrets
import threading

_state = {"run": None, "stand": None, "term": None}
TOKEN = secrets.token_hex(16)   # терминал выполняет команды: только со страницы этого сервера
_lock = threading.RLock()
MAX_STEPS = 200_000          # столько шагов записываем без прореживания


def _need_numpy():
    try:
        import numpy  # noqa: F401
    except ImportError:
        raise ValueError("для симуляции нужен numpy: pip install numpy")


def _check_local(handler, token=True):
    """Терминал = выполнение команд. Защита от чужих страниц: Host только локальный (DNS rebinding),
    и секретный заголовок X-BB-Token, который чужой сайт не может ни прочитать, ни подставить (CSRF)."""
    host = (handler.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise PermissionError("терминал доступен только по адресу 127.0.0.1")
    if token and not secrets.compare_digest(handler.headers.get("X-BB-Token") or "", TOKEN):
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
    if path == "/api/sim/term/read":
        t = _state["term"]
        if not t:
            return {"running": False}
        return {"running": True, **t.read(int(q.get("pos") or 0))}
    raise ValueError("нет такого адреса терминала")


def _term_post(handler, path, body):
    from . import term
    _check_local(handler)
    with _lock:
        t = _state["term"]
        if path == "/api/sim/term/start":
            if t:
                t.close()
                _state["term"] = None
            cwd = (body.get("cwd") or "").strip()
            if not cwd:
                raise ValueError("укажите папку проекта")
            port = None
            if body.get("stand", True) and _state["stand"] is None and (body.get("schematic") or body.get("board")):
                handle_post(handler, "/api/sim/stand/start", body)
            if _state["stand"]:
                port = _state["stand"].port.path
            _state["term"] = term.Terminal(cwd, port)
            return {"running": True, **_state["term"].read(0)}
        if path == "/api/sim/term/stop":
            if t:
                t.close()
            _state["term"] = None
            return {"running": False}
        if not t:
            raise ValueError("терминал не запущен")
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


def handle_get(handler, path, q):
    if path.startswith("/api/sim/term/"):
        return _term_get(handler, path, q)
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
    t = _state.get("term")
    if t:
        t.close()


def register():
    import atexit
    from .. import server
    atexit.register(_shutdown)
    server.register_get("/api/sim/", _safe(handle_get))
    server.register_post("/api/sim/", _safe(handle_post))

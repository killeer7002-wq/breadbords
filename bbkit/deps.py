"""Зависимости редактора ставятся сами при первом запуске bb.py.

Сам редактор работает на стандартной библиотеке; симуляции нужен numpy, а программам, которые
запускаются во встроенном терминале, — обычно pyserial и то, что в requirements.txt их проекта.

Если чего-то из requirements.txt этой папки не хватает, bb.py:
  1. создаёт окружение ~/.cache/bb-breadboard/venv-pyXY (с доступом к системным пакетам),
     ставит туда requirements.txt и перезапускается в нём;
  2. если venv создать нельзя (нет python3-venv), ставит пакеты в ~/.cache/bb-breadboard/site-pyXY
     через pip --target и добавляет эту папку в путь;
  3. если и это не вышло (нет pip или сети) — пишет, что поставить руками, и запускает редактор
     без симуляции.
Отключить: BB_NO_AUTO_DEPS=1. Папка окружения: BB_HOME.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
REQ_FILE = HERE / "requirements.txt"
MODULES = {"numpy": "numpy", "pyserial": "serial"}      # пакет pip → имя модуля для проверки


def home() -> Path:
    return Path(os.environ.get("BB_HOME") or Path.home() / ".cache" / "bb-breadboard")


def tag() -> str:
    return f"py{sys.version_info[0]}{sys.version_info[1]}"


def venv_dir() -> Path:
    return home() / f"venv-{tag()}"


def venv_python(d: Path) -> Path:
    return d / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def requirements() -> list[str]:
    try:
        lines = REQ_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return list(MODULES)
    return [ln.split("#")[0].strip() for ln in lines if ln.split("#")[0].strip()]


def _pkg_name(req: str) -> str:
    for sep in "<>=!~;[ ":
        req = req.split(sep)[0]
    return req.strip().lower()


def missing() -> list[str]:
    out = []
    for req in requirements():
        mod = MODULES.get(_pkg_name(req), _pkg_name(req).replace("-", "_"))
        if importlib.util.find_spec(mod) is None:
            out.append(req)
    return out


def _say(msg: str):
    print(f"[bb] {msg}", file=sys.stderr, flush=True)


def _run(cmd: list) -> bool:
    try:
        return subprocess.call([str(c) for c in cmd]) == 0
    except OSError:
        return False


def _try_venv(need: list[str]) -> Path | None:
    d = venv_dir()
    py = venv_python(d)
    if not py.exists():
        _say(f"не хватает {', '.join(need)} — создаю окружение {d} (один раз)…")
        d.parent.mkdir(parents=True, exist_ok=True)
        if not _run([sys.executable, "-m", "venv", "--system-site-packages", d]) or not py.exists():
            shutil.rmtree(d, ignore_errors=True)
            return None
    check = "; ".join(f"import {MODULES.get(_pkg_name(r), _pkg_name(r))}" for r in need)
    if subprocess.call([str(py), "-c", check], stderr=subprocess.DEVNULL) != 0:
        _say("ставлю пакеты: " + ", ".join(need))
        if not _run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q", *need]):
            return None
    return py


def _try_target(need: list[str]) -> bool:
    t = home() / f"site-{tag()}"
    _say(f"venv недоступен — ставлю {', '.join(need)} в {t}")
    t.mkdir(parents=True, exist_ok=True)
    if not _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q",
                 "--target", t, *need]):
        return False
    add_site(t)
    return True


def add_site(t: Path):
    sys.path.insert(0, str(t))
    pp = os.environ.get("PYTHONPATH", "")
    os.environ["PYTHONPATH"] = str(t) + (os.pathsep + pp if pp else "")   # и для программ из терминала
    importlib.invalidate_caches()


def ensure(script: str, argv: list[str]):
    """Вызывается из bb.py до всего остального. Может перезапустить процесс в окружении."""
    if os.environ.get("BB_NO_AUTO_DEPS"):
        return
    t = home() / f"site-{tag()}"
    if t.is_dir() and str(t) not in sys.path:
        add_site(t)
    need = missing()
    if not need:
        return
    if os.environ.get("BB_BOOTSTRAPPED"):        # уже в нашем окружении, а пакетов всё равно нет
        _say("в окружении нет " + ", ".join(need) + "; симуляция будет недоступна")
        return
    py = _try_venv(need)
    if py is not None:
        os.environ["BB_BOOTSTRAPPED"] = "1"
        sys.stdout.flush()
        sys.stderr.flush()
        if os.name == "nt":                     # на Windows execv не заменяет процесс по-настоящему
            sys.exit(subprocess.call([str(py), script, *argv]))
        os.execv(str(py), [str(py), script, *argv])
    if _try_target(need) and not missing():
        return
    _say("не удалось поставить автоматически: " + ", ".join(need))
    _say("поставьте руками, например:  sudo apt install python3-numpy python3-serial  "
         "или  python3 -m pip install --user numpy pyserial")
    _say("редактор работает и без них, недоступна только симуляция")


def in_own_env() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def project_requirements_cmd(cwd: str) -> str | None:
    """Команда для терминала: поставить requirements.txt открытого проекта в окружение редактора.
    Только когда редактор работает в своём venv (системный python не трогаем) и файл изменился
    с прошлой успешной установки."""
    req = Path(cwd) / "requirements.txt"
    if not in_own_env() or not req.is_file():
        return None
    try:
        digest = hashlib.sha256(req.read_bytes()).hexdigest()[:16]
    except OSError:
        return None
    stamp = Path(sys.prefix) / f".bb-req-{hashlib.sha256(str(req).encode()).hexdigest()[:12]}"
    if stamp.exists() and stamp.read_text().strip() == digest:
        return None
    return (f"python3 -m pip install --disable-pip-version-check -q -r requirements.txt "
            f"&& echo {digest} > '{stamp}' && echo 'зависимости проекта установлены'")

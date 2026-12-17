"""Терминал «как на настоящей установке»: оболочка в папке проекта, где виртуальная ESP32 видна как
USB-порт.

Порт виртуальной ESP32 — псевдотерминал (/dev/pts/N), а программы обычно ищут /dev/ttyUSB* или
/dev/ttyACM* (или serial.tools.list_ports). Создать /dev/ttyUSB0 без прав root нельзя, поэтому
для программ на Python в оболочке подкладывается sitecustomize.py: он добавляет виртуальный порт
первым в результаты glob("/dev/ttyUSB*") и serial.tools.list_ports.comports(). Так
``python3 -m pbit measure 1 2`` и подобные программы находят «стенд» сами, без --port.
Другим программам путь порта доступен в переменных BB_VIRTUAL_SERIAL и BB_PORT, есть и симлинк.
"""
from __future__ import annotations

import os
import signal
import sys
import subprocess
import tempfile
import threading
from pathlib import Path

SHIM = r'''
# Подложено редактором макеток (bbkit/sim/term.py): виртуальная ESP32 видна как USB-порт.
import os as _os
_P = _os.environ.get("BB_VIRTUAL_SERIAL")
if _P:
    import glob as _glob
    _orig_glob = _glob.glob

    def _bb_glob(pattern, *a, **k):
        res = _orig_glob(pattern, *a, **k)
        if isinstance(pattern, str) and pattern.startswith(("/dev/ttyUSB", "/dev/cu.usbserial", "/dev/cu.SLAB")) \
                and _P not in res:
            res = [_P] + list(res)
        return res
    _glob.glob = _bb_glob

    import sys as _sys
    import importlib.abc as _abc
    import importlib.util as _util

    class _BBFinder(_abc.MetaPathFinder):
        """После импорта serial.tools.list_ports добавить виртуальный порт в comports()."""
        def find_spec(self, name, path, target=None):
            if name != "serial.tools.list_ports":
                return None
            _sys.meta_path.remove(self)
            try:
                spec = _util.find_spec(name)
            finally:
                _sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return spec
            orig_exec = spec.loader.exec_module

            def exec_module(module):
                orig_exec(module)
                comports = getattr(module, "comports", None)
                if comports is None:
                    return
                try:
                    from serial.tools.list_ports_common import ListPortInfo
                except Exception:
                    return

                def bb_comports(*a, **k):
                    ports = [x for x in comports(*a, **k) if getattr(x, "device", None) != _P]
                    info = ListPortInfo(_P, skip_link_detection=True) if "skip_link_detection" in \
                        ListPortInfo.__init__.__code__.co_varnames else ListPortInfo(_P)
                    info.description = "Virtual ESP32 (breadboard sim)"
                    info.hwid = "USB VID:PID=10C4:EA60 SER=SIM"
                    info.vid, info.pid = 0x10C4, 0xEA60
                    return [info] + ports
                module.comports = bb_comports
            spec.loader.exec_module = exec_module
            return spec
    _sys.meta_path.insert(0, _BBFinder())

    # Виртуальная ESP32 считает медленнее настоящей: пока она занята командой (есть файл-метка
    # BB_VIRTUAL_BUSY, его процесс жив), чтение строки из её порта не кончается пустым ответом по
    # таймауту, а ждёт ответа. Для других портов и для настоящей платы ничего не меняется.
    _BUSY = _os.environ.get("BB_VIRTUAL_BUSY", "")
    _REAL_P = _os.path.realpath(_P)

    def _bb_busy():
        try:
            with open(_BUSY) as f:
                pid = int(f.read().strip() or 0)
        except (OSError, ValueError):
            return False
        try:
            _os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return True

    def _bb_patch_serial(module):
        S = getattr(module, "Serial", None)
        if S is None or getattr(S, "_bb_patched", False) or not _BUSY:
            return
        orig_readline = S.readline

        def readline(self, *a, **k):
            r = orig_readline(self, *a, **k)
            if r.endswith(b"\n") or _os.path.realpath(str(getattr(self, "port", "") or "")) != _REAL_P:
                return r
            while not r.endswith(b"\n"):
                busy = _bb_busy()
                r += orig_readline(self, *a, **k)     # и ещё одно чтение сразу после конца команды
                if not busy:
                    break
            return r
        S.readline = readline
        S._bb_patched = True

    class _BBSerialFinder(_abc.MetaPathFinder):
        """После импорта serial — подменить Serial.readline (см. выше)."""
        def find_spec(self, name, path, target=None):
            if name != "serial":
                return None
            _sys.meta_path.remove(self)
            try:
                spec = _util.find_spec(name)
            finally:
                _sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return spec
            orig_exec = spec.loader.exec_module

            def exec_module(module):
                orig_exec(module)
                _bb_patch_serial(module)
            spec.loader.exec_module = exec_module
            return spec
    if _BUSY:
        _sys.meta_path.insert(0, _BBSerialFinder())
'''


def _utf8_tail(b: bytes) -> int:
    """Сколько байт в конце b — начало ещё не дописанного символа UTF-8."""
    for i in range(1, min(4, len(b)) + 1):
        c = b[-i]
        if c < 0x80:
            return 0
        if c >= 0xC0:
            need = 2 if c < 0xE0 else 3 if c < 0xF0 else 4
            return i if need > i else 0
    return 0


UPLOAD_SHIM = r'''#!{python}
# Подложено редактором макеток (bbkit/sim/term.py) только в терминал симуляции: виртуальную ESP32
# не прошивают — она сама выполняет прошивку bench. Сборка идёт как обычно (ошибки компиляции видны),
# загрузка пропускается и считается успешной.
import os, shutil, subprocess, sys
name = os.path.basename(sys.argv[0])
here = os.path.dirname(os.path.abspath(sys.argv[0]))
path = os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.abspath(p or ".") != here)
real = shutil.which(name, path=path)
args = sys.argv[1:]
MSG = ("[симуляция] загрузка в виртуальную ESP32 не нужна: она уже выполняет прошивку bench "
       "(те же команды). Шить настоящую плату — из терминала «Настоящая установка».")
if name in ("pio", "platformio"):
    out, skipped, i = [], False, 0
    while i < len(args):
        a = args[i]
        if a in ("-t", "--target") and i + 1 < len(args) and args[i + 1] in ("upload", "uploadfs", "uploadfsota", "program"):
            skipped, i = True, i + 2
            continue
        if a.startswith("--target=") and a.split("=", 1)[1] in ("upload", "uploadfs", "program"):
            skipped, i = True, i + 1
            continue
        out.append(a)
        i += 1
    if not skipped:
        sys.exit(subprocess.call([real] + args) if real else 127)
    code = subprocess.call([real] + out) if real else 0
    if code == 0:
        envs = [out[j + 1] for j, a in enumerate(out[:-1]) if a in ("-e", "--environment")]
        if envs and any(e != "bench" for e in envs):
            print(f"[симуляция] внимание: виртуальная ESP32 умеет только прошивку bench, а собрано {', '.join(envs)}")
        print(MSG)
    sys.exit(code)
# esptool: write_flash / write-flash — пропустить, остальное (chip_id и т. п.) — отказ с пояснением
if any(a.replace("-", "_") in ("write_flash", "erase_flash", "erase_region") for a in args):
    print(MSG)
    sys.exit(0)
print("[симуляция] esptool не работает с виртуальной ESP32 (это не загрузчик ESP32). " + MSG.split(". ", 1)[1])
sys.exit(1)
'''


def sim_bin() -> str:
    """Обёртки pio/platformio/esptool для терминала симуляции."""
    d = Path(shim_dir()) / "simbin"
    d.mkdir(exist_ok=True)
    text = UPLOAD_SHIM.replace("{python}", sys.executable)
    for name in ("pio", "platformio", "esptool", "esptool.py"):
        f = d / name
        if not f.exists() or f.read_text() != text:
            f.write_text(text)
            f.chmod(0o755)
    return str(d)


def _take_tty():
    """В дочернем процессе после setsid: сделать pty управляющим терминалом — тогда Ctrl+C (\\x03)
    доходит до программы на переднем плане, как в обычном терминале."""
    import fcntl
    import termios
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    # если сервер запущен в фоне (cmd &), SIGINT у него «игнорируется» и это наследуется — вернуть как было
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP):
        signal.signal(sig, signal.SIG_DFL)


def shim_dir() -> str:
    d = Path(tempfile.gettempdir()) / f"bb-sim-shim-{os.getuid()}"
    d.mkdir(exist_ok=True)
    f = d / "sitecustomize.py"
    if not f.exists() or f.read_text() != SHIM:
        f.write_text(SHIM)
    return str(d)


BB_PY = Path(__file__).resolve().parents[2] / "bb.py"


def shell_env(port: str | None, cwd: str, ws=None, real: bool = False) -> dict:
    """ws — среда (workspace.Workspace): тогда в PATH команды export_dir, mount_dir, real, …
    real — терминал настоящей установки: без подмены порта, в папке проекта."""
    env = dict(os.environ)
    for k in ("BB_VIRTUAL_SERIAL", "BB_PORT", "BB_REAL", "BB_VIRTUAL_BUSY"):
        env.pop(k, None)
    if real:
        port = None
        env["BB_REAL"] = "1"
    if port:
        env["BB_VIRTUAL_SERIAL"] = port
        env["BB_PORT"] = port
        from .vserial import busy_path
        env["BB_VIRTUAL_BUSY"] = busy_path(port)
        pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = shim_dir() + (os.pathsep + pp if pp else "")
    # проект «импортирован»: его корень в PYTHONPATH, как при запуске из его папки
    pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = pp + (os.pathsep if pp else "") + cwd
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):     # редактор в своём venv: python3 — оттуда
        bindir = os.path.dirname(sys.executable)
        env["PATH"] = bindir + os.pathsep + env.get("PATH", "")
        env["VIRTUAL_ENV"] = sys.prefix
    if ws is not None:
        from .workspace import write_bin
        env["BB_PROJECT"] = str(ws.src)
        env["BB_ENV"] = str(ws.root)
        env["BB_SHIM_DIR"] = shim_dir()
        env["PATH"] = str(write_bin(Path(shim_dir()), sys.executable, str(BB_PY))) + os.pathsep + env.get("PATH", "")
    env["TERM"] = "dumb"
    if real:
        env["PS1"] = r"[настоящая] \W$ "
    else:
        env["PS1"] = (r"[симуляция" + (" + стенд" if port else "") + r"] \W$ ") if ws is not None else r"[стенд-сим] \W$ "
    sb = str(Path(shim_dir()) / "simbin")
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if p != sb)
    if port:                     # pio upload / esptool в симуляции: собрать, но не шить виртуальную ESP32
        env["PATH"] = sim_bin() + os.pathsep + env["PATH"]
    env.pop("PROMPT_COMMAND", None)
    return env


class Terminal:
    """bash на псевдотерминале. Вывод копится в буфер, браузер забирает его по кусочкам."""

    MAX = 2_000_000

    def __init__(self, cwd: str, port: str | None, ws=None, real: bool = False, tid: int = 0):
        import pty
        self.ws, self.real, self.id = ws, real, tid
        if real:
            port = None
            cwd = str(ws.src if ws is not None else Path(cwd).expanduser().resolve())
        else:
            cwd = str(ws.root if ws is not None else Path(cwd).expanduser().resolve())
        if not Path(cwd).is_dir():
            raise ValueError(f"нет такой папки: {cwd}")
        self.cwd = cwd
        self.port = port
        self.master, slave = pty.openpty()
        shell = os.environ.get("BB_SHELL", "/bin/bash")
        args = [shell, "--noprofile", "--norc", "--noediting", "-i"] if shell.endswith("bash") else [shell, "-i"]
        self.env = shell_env(port, cwd, ws, real)
        self.proc = subprocess.Popen(args, cwd=cwd, env=self.env, stdin=slave, stdout=slave,
                                     stderr=slave, start_new_session=True, close_fds=True,
                                     preexec_fn=_take_tty)
        os.close(slave)
        if real:
            hello = (f"НАСТОЯЩАЯ УСТАНОВКА: папка проекта {cwd}, настоящие порты (без подмены).\r\n"
                     + ("Что программы запишут в папки проекта, видно в среде симуляции как ИМЯ@real.\r\n" if ws is not None else ""))
        elif ws is not None:
            hello = (f"Проект: {ws.src}\r\nСреда (копия, сюда пишут программы): {cwd}\r\n"
                     "Команды среды: export_dir, mount_dir, unmount_dir, mounts, real, runs, compare_runs, "
                     "env_sync; справка: env_help\r\n")
        else:
            hello = f"Папка проекта: {cwd}\r\n"
        if real:
            pass
        elif port:
            hello += f"Виртуальная ESP32: {port} (программы на Python найдут её как /dev/ttyUSB*, путь также в $BB_PORT)\r\n"
        else:
            hello += "Без виртуального стенда.\r\n"
        self.buf = bytearray(hello.encode())
        self.base = 0              # сколько байт отрезано с начала буфера
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._reader, daemon=True, name="bb-term")
        self.thread.start()
        from ..deps import project_requirements_cmd
        cmd = None if real else project_requirements_cmd(cwd)
        if cmd:                     # requirements.txt проекта — в окружение редактора, на виду в терминале
            self.write(cmd + "\n")

    def _reader(self):
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                break
            if not data:
                break
            with self.lock:
                self.buf += data
                if len(self.buf) > self.MAX:
                    cut = len(self.buf) - self.MAX
                    del self.buf[:cut]
                    self.base += cut

    def write(self, text: str):
        os.write(self.master, text.encode())

    def signal(self, name: str):
        sig = {"int": signal.SIGINT, "term": signal.SIGTERM, "kill": signal.SIGKILL}[name]
        if name == "int":
            self.write("\x03")      # как Ctrl+C в терминале: процессу на переднем плане
            return
        try:
            os.killpg(self.proc.pid, sig)
        except ProcessLookupError:
            pass

    def shell_cwd(self) -> str:
        try:
            return os.readlink(f"/proc/{self.proc.pid}/cwd")      # где сейчас оболочка (после cd)
        except OSError:
            return self.cwd

    def complete(self, line: str) -> dict:
        """Дополнение по Tab: последнее слово строки → варианты (команды, файлы, переменные), как в bash.
        Строка редактируется в браузере, поэтому дополнение считает отдельный bash (compgen) в той же
        папке и с тем же окружением."""
        import shlex
        i = max(line.rfind(c) for c in " \t|;&<>(") + 1
        word, head = line[i:], line[:i]
        first = not head.strip() or head.rstrip()[-1:] in "|;&("
        if word.startswith("$"):
            spec, arg, pre = "-v", word[1:], "$"
        elif first and "/" not in word:
            spec, arg, pre = "-c", word, ""
        else:
            spec, arg, pre = "-f", word, ""
        cwd = self.shell_cwd()
        try:
            out = subprocess.run(["bash", "--noprofile", "--norc", "-c", f'compgen {spec} -- "$1" | head -500', "_", arg],
                                 cwd=cwd, env=self.env, capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        items = sorted(set(x for x in out.splitlines() if x))
        res = []
        for x in items:
            p = x if os.path.isabs(os.path.expanduser(x)) else os.path.join(cwd, x)
            isdir = spec == "-f" and os.path.isdir(os.path.expanduser(p))
            q = shlex.quote(x) if spec == "-f" and any(c in x for c in " '\"()&;|<>$") else x
            res.append(pre + q + ("/" if isdir else ""))
        return {"word": word, "start": i, "items": res[:500]}

    def read(self, pos: int) -> dict:
        with self.lock:
            start = max(pos - self.base, 0)
            data = bytes(self.buf[start:])
            end = self.base + len(self.buf)
        cut = _utf8_tail(data)          # не резать букву пополам: неполный хвост заберём в следующий раз
        if cut:
            data, end = data[:-cut], end - cut
        return {"pos": end, "text": data.decode(errors="replace"), "alive": self.proc.poll() is None,
                "cwd": self.cwd, "port": self.port, "lost": pos < self.base,
                "project": str(self.ws.src) if self.ws is not None else None,
                "id": self.id, "kind": "real" if self.real else "sim"}

    def close(self):
        try:
            os.killpg(self.proc.pid, signal.SIGHUP)
        except ProcessLookupError:
            pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
        try:
            os.close(self.master)
        except OSError:
            pass

"""Виртуальная среда проекта: своя копия импортированной папки, связи с настоящей папкой (.mounts),
запуск на настоящей установке и сравнение прогонов.

Зачем. Программа, запущенная на симуляции, пишет результаты туда же, куда на настоящем стенде
(например, data/…). Чтобы они не смешивались с настоящими данными, проект импортируется в среду —
копию в ~/.cache/bb-breadboard/envs/<имя>-<хэш>/ — и в терминале работает она. Связь с настоящей
папкой описывает файл .mounts в корне проекта (он создаётся при первом импорте):

    # СРЕДА -> ПРОЕКТ  запись в папку среды сразу копируется в папку проекта (зеркало)
    sim_runs -> data/sim_runs
    # СРЕДА <- ПРОЕКТ  папка проекта видна в среде под другим именем (данные настоящей установки);
    #                  в копию среды она не попадает
    data@real <- data
    # ! ПУТЬ           не копировать в среду
    ! big_logs

Пути слева — от корня среды, справа — от корня проекта (или абсолютные). Команды в терминале:
export_dir, mount_dir, unmount_dir, mounts, real, compare_runs, env_sync, env_help
(все они вызывают ``bb.py env …``).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

SKIP_NAMES = {".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "node_modules", ".mypy_cache",
              ".pytest_cache", ".ipynb_checkpoints", ".DS_Store", ".pio", ".tox"}
DATA_NAMES = ("data", "runs", "results", "output", "out", "logs", "measurements")
MAX_FILE = 200 * 1024 * 1024          # больше — не копируем (видно через <- в среде)
REAL_SUFFIX = "@real"
MOUNTS_FILE = ".mounts"
MOUNTS_HEADER = """# .mounts — связи виртуальной среды редактора макеток с этой папкой (см. tools/breadboard/SIM.md).
# Пути слева — в среде (копии проекта), справа — в этой папке или абсолютные.
#   СРЕДА -> ПРОЕКТ   всё, что записано в папку среды, сразу копируется сюда
#   СРЕДА <- ПРОЕКТ   эта папка видна в среде под другим именем (данные настоящей установки);
#                     в копию среды она не попадает
#   ! ПУТЬ            не копировать в среду
"""


def home() -> Path:
    return Path(os.environ.get("BB_HOME") or Path.home() / ".cache" / "bb-breadboard")


# ------------------------------------------------------------------ .mounts
class Mount:
    __slots__ = ("kind", "env", "proj")

    def __init__(self, kind: str, env: str, proj: str = ""):
        self.kind, self.env, self.proj = kind, env.strip().strip("/"), proj.strip()

    def line(self) -> str:
        if self.kind == "skip":
            return f"! {self.env}"
        return f"{self.env} {'->' if self.kind == 'out' else '<-'} {self.proj}"

    def as_dict(self) -> dict:
        return {"kind": self.kind, "env": self.env, "proj": self.proj, "line": self.line()}


def parse_mounts(text: str) -> list[Mount]:
    out = []
    for raw in text.splitlines():
        ln = raw.split("#", 1)[0].strip()
        if not ln:
            continue
        if ln.startswith("!"):
            out.append(Mount("skip", ln[1:].strip()))
        elif "->" in ln:
            a, b = ln.split("->", 1)
            out.append(Mount("out", a, b))
        elif "<-" in ln:
            a, b = ln.split("<-", 1)
            out.append(Mount("in", a, b))
        else:
            raise ValueError(f".mounts: непонятная строка «{raw.strip()}» (нужно A -> B, A <- B или ! A)")
    return out


def _sig(p: Path):
    st = p.stat()
    return [st.st_mtime_ns, st.st_size]


def _walk(root: Path, skip_rel: set[str], follow=False):
    """Файлы под root (относительные пути), без служебных папок и skip_rel."""
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow):
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        keep = []
        for d in dirnames:
            rd = f"{rel_dir}/{d}" if rel_dir else d
            if d in SKIP_NAMES or rd in skip_rel:
                continue
            if not follow and os.path.islink(os.path.join(dirpath, d)):
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in filenames:
            rf = f"{rel_dir}/{f}" if rel_dir else f
            if f in SKIP_NAMES or f.endswith(".pyc") or rf in skip_rel:
                continue
            yield rf


class Workspace:
    """Среда для папки проекта src."""

    def __init__(self, src: str | Path, root: str | Path | None = None):
        self.src = Path(src).expanduser().resolve()
        if not self.src.is_dir():
            raise ValueError(f"нет такой папки: {self.src}")
        h = hashlib.sha256(str(self.src).encode()).hexdigest()[:8]
        self.root = Path(root) if root else home() / "envs" / f"{self.src.name}-{h}"
        self.meta_path = self.root.parent / f".{self.root.name}.json"
        self.lock = threading.RLock()
        self.log: list[str] = []

    # ---------------------------------------------------------- состояние
    @classmethod
    def from_env(cls) -> "Workspace":
        src, root = os.environ.get("BB_PROJECT"), os.environ.get("BB_ENV")
        if not src or not root:
            raise ValueError("команда работает в терминале среды (bb.py sim-shell или вкладка «Терминал»)")
        return cls(src, root)

    def meta(self) -> dict:
        try:
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"src": str(self.src), "files": {}, "mirrors": {}}

    def save_meta(self, m: dict):
        self.meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    def mounts_path(self) -> Path:
        return self.src / MOUNTS_FILE

    def mounts(self) -> list[Mount]:
        try:
            return parse_mounts(self.mounts_path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def proj_path(self, p: str) -> Path:
        q = Path(p).expanduser()
        return q if q.is_absolute() else self.src / q

    def env_path(self, p: str, cwd: str | None = None) -> Path:
        """Путь в среде: относительный — от cwd (если он внутри среды) или от корня."""
        q = Path(p).expanduser()
        if not q.is_absolute():
            base = Path(cwd) if cwd and self._inside(Path(cwd), self.root) else self.root
            q = base / q
        q = Path(os.path.normpath(q))
        if not self._inside(q, self.root):
            raise ValueError(f"{p}: путь вне среды {self.root}")
        return q

    def rel_env(self, p: Path) -> str:
        return Path(os.path.normpath(p)).relative_to(self.root).as_posix()

    @staticmethod
    def _inside(p: Path, root: Path) -> bool:
        p, root = os.path.normpath(p), os.path.normpath(root)
        return p == root or p.startswith(root + os.sep)

    def _say(self, msg: str):
        self.log.append(msg)
        del self.log[:-200]

    # ---------------------------------------------------------- .mounts: создание и правка
    def ensure_mounts_file(self) -> list[str]:
        """Первый импорт: создать .mounts. Папки с данными (data, runs, …) и очень большие —
        видны в среде как ИМЯ@real, а не копируются."""
        f = self.mounts_path()
        if f.exists():
            return []
        lines = []
        for d in sorted(self.src.iterdir()):
            if d.is_dir() and not d.is_symlink() and d.name not in SKIP_NAMES and d.name.lower() in DATA_NAMES:
                lines.append(Mount("in", d.name + REAL_SUFFIX, d.name).line())
        f.write_text(MOUNTS_HEADER + "".join(ln + "\n" for ln in lines), encoding="utf-8")
        return lines

    def add_mount(self, m: Mount):
        with self.lock:
            cur = self.mounts()
            for x in cur:
                if x.kind == m.kind and x.env == m.env and x.proj == m.proj:
                    return False
                if x.kind != "skip" and m.kind != "skip" and x.env == m.env:
                    raise ValueError(f"{m.env} уже связана: {x.line()} (сначала unmount_dir {m.env})")
            f = self.mounts_path()
            text = f.read_text(encoding="utf-8") if f.exists() else MOUNTS_HEADER
            if text and not text.endswith("\n"):
                text += "\n"
            f.write_text(text + m.line() + "\n", encoding="utf-8")
            self._copy_mounts_into_env()
            return True

    def remove_mount(self, env_rel: str) -> list[str]:
        with self.lock:
            f = self.mounts_path()
            if not f.exists():
                return []
            env_rel = env_rel.strip().strip("/")
            kept, removed = [], []
            for raw in f.read_text(encoding="utf-8").splitlines():
                ln = raw.split("#", 1)[0].strip()
                ms = parse_mounts(ln) if ln else []
                if ms and ms[0].env == env_rel:
                    removed.append(raw.strip())
                    if ms[0].kind == "in":
                        link = self.root / env_rel
                        if link.is_symlink():
                            link.unlink()
                    continue
                kept.append(raw)
            f.write_text("\n".join(kept) + "\n", encoding="utf-8")
            self._copy_mounts_into_env()
            return removed

    def _copy_mounts_into_env(self):
        f = self.mounts_path()
        if f.exists() and self.root.is_dir():
            shutil.copy2(f, self.root / MOUNTS_FILE)

    # ---------------------------------------------------------- импорт / обновление копии
    def _import_skip(self, mounts) -> set[str]:
        skip = set()
        for m in mounts:
            if m.kind == "skip":
                skip.add(m.env)
            elif m.kind == "in":
                pp = self.proj_path(m.proj)
                if self._inside(pp, self.src):
                    skip.add(pp.relative_to(self.src).as_posix())
        return skip

    def sync_from_project(self) -> dict:
        """Скопировать в среду новое и изменившееся в проекте. Файлы, которые изменили или создали в
        среде, не трогаем; если файл поменялся и там, и там — версия среды сохраняется рядом как
        ИМЯ.env-old, а в среду приходит версия проекта."""
        with self.lock:
            created = self.ensure_mounts_file()
            mounts = self.mounts()
            self.root.mkdir(parents=True, exist_ok=True)
            m = self.meta()
            files = m.get("files", {})
            skip = self._import_skip(mounts)
            st = {"copied": 0, "updated": 0, "kept_env": 0, "conflicts": [], "removed": 0, "big": [],
                  "created_mounts": created}
            seen = set()
            for rel in _walk(self.src, skip):
                sp = self.src / rel
                if sp.is_symlink() and not sp.exists():
                    continue
                try:
                    ssig = _sig(sp)
                except OSError:
                    continue
                if ssig[1] > MAX_FILE:
                    st["big"].append(rel)
                    continue
                seen.add(rel)
                ep = self.root / rel
                rec = files.get(rel)
                if ep.exists() or ep.is_symlink():
                    try:
                        esig = _sig(ep)
                    except OSError:
                        esig = None
                    if rec and rec["src"] == ssig:
                        continue                                  # в проекте не менялся
                    if rec and esig != rec["env"]:
                        bak = ep.with_name(ep.name + ".env-old")
                        shutil.copy2(ep, bak)
                        st["conflicts"].append(rel)
                    elif not rec:
                        if esig and esig[1] == ssig[1] and _same(ep, sp):
                            files[rel] = {"src": ssig, "env": esig}
                            continue
                        st["kept_env"] += 1                       # создан в среде — не трогаем
                        continue
                    st["updated"] += 1
                else:
                    if rec:                                       # удалили в среде — не возвращаем
                        files[rel] = {"src": ssig, "env": None}
                        continue
                    st["copied"] += 1
                ep.parent.mkdir(parents=True, exist_ok=True)
                if ep.is_symlink():
                    ep.unlink()
                shutil.copy2(sp, ep)
                files[rel] = {"src": ssig, "env": _sig(ep)}
            for rel in list(files):
                if rel in seen:
                    continue
                ep = self.root / rel
                rec = files.pop(rel)
                if rec.get("env") and ep.exists() and _sig(ep) == rec["env"]:
                    ep.unlink()                                   # удалён в проекте, в среде не меняли
                    st["removed"] += 1
            m.update(src=str(self.src), files=files, synced=time.time())
            self.save_meta(m)
            self._copy_mounts_into_env()
            st["links"] = self.ensure_links(mounts)
            st["mirrored"] = self.push_mirrors(mounts)
            return st

    def ensure_links(self, mounts=None) -> list[str]:
        """СРЕДА <- ПРОЕКТ: ссылка в среде на папку проекта. Ссылки на проект, которых в .mounts
        больше нет, убираются."""
        made = []
        mounts = mounts if mounts is not None else self.mounts()
        want = {mt.env for mt in mounts if mt.kind == "in"}
        if self.root.is_dir():
            for x in self.root.iterdir():
                if x.is_symlink() and x.name not in want and self._inside(Path(os.readlink(x)), self.src):
                    x.unlink()
        for mt in mounts:
            if mt.kind != "in":
                continue
            target = self.proj_path(mt.proj)
            link = self.root / mt.env
            if link.is_symlink():
                if os.readlink(link) == str(target):
                    continue
                link.unlink()
            elif link.exists():
                self._say(f"{mt.env}: в среде уже есть такая папка, ссылка на {target} не создана")
                continue
            if not target.exists():
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, link, target_is_directory=target.is_dir())
            made.append(mt.env)
        return made

    # ---------------------------------------------------------- зеркала СРЕДА -> ПРОЕКТ
    def push_mirrors(self, mounts=None) -> int:
        """Скопировать новое/изменённое из папок среды в связанные папки проекта. Удаления не переносим."""
        n = 0
        with self.lock:
            m = self.meta()
            state = m.setdefault("mirrors", {})
            for mt in mounts if mounts is not None else self.mounts():
                if mt.kind != "out":
                    continue
                a, b = self.root / mt.env, self.proj_path(mt.proj)
                if not a.exists():
                    continue
                key = mt.line()
                done = state.setdefault(key, {})
                items = [""] if a.is_file() else list(_walk(a, set()))
                for rel in items:
                    sp = a / rel if rel else a
                    dp = b / rel if rel else b
                    try:
                        sig = _sig(sp)
                    except OSError:
                        continue
                    if done.get(rel) == sig and dp.exists():
                        continue
                    dp.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sp, dp)
                    done[rel] = sig
                    n += 1
            if n:
                self.save_meta(m)
        return n

    def export(self, a: str, b: str, cwd: str | None = None) -> tuple[int, Path]:
        """Однократно скопировать файл/папку среды на компьютер (b — от корня проекта или абсолютный)."""
        sp = self.env_path(a, cwd)
        if not sp.exists():
            raise ValueError(f"{a}: нет в среде")
        dp = self.proj_path(b)
        n = 0
        if sp.is_file():
            if dp.is_dir():
                dp = dp / sp.name
            dp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp, dp)
            return 1, dp
        for rel in _walk(sp, set(), follow=True):
            t = dp / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp / rel, t)
            n += 1
        return n, dp

    # ---------------------------------------------------------- настоящая установка
    def snapshot(self) -> dict:
        out = {}
        for rel in _walk(self.src, set()):
            try:
                out[rel] = _sig(self.src / rel)
            except OSError:
                pass
        return out

    def adopt_real_changes(self, before: dict, after: dict | None = None) -> dict:
        """После запуска на настоящей установке: что изменилось в проекте, показать в среде.
        Папки, которых ещё нет в .mounts, связываются как ИМЯ@real <- ИМЯ."""
        after = self.snapshot() if after is None else after
        changed = sorted(r for r, s in after.items() if before.get(r) != s)
        mounts = self.mounts()
        ins = [(mt, self.proj_path(mt.proj)) for mt in mounts if mt.kind == "in"]
        shown, added, other = [], [], []
        files = self.meta().get("files", {})
        tops_copied = {r.split("/")[0] for r in files}
        tops_before = {r.split("/")[0] for r in before}
        known_new = {r.split("/")[0] for r in changed} - tops_before      # папок не было до запуска

        def copied(top):
            return top in tops_copied or (self.root / top).is_dir() and not (self.root / top).is_symlink()
        for rel in changed:
            p = self.src / rel
            hit = next(((mt, t) for mt, t in ins if self._inside(p, t)), None)
            if hit is None:
                top = rel.split("/")[0]
                # код и прочее, что уже скопировано в среду (pbit/, tools/ …), не подменяем ссылкой:
                # иначе симуляция потеряет свою копию. Такие изменения приходят через env_sync.
                if "/" not in rel or (top not in known_new and top.lower() not in DATA_NAMES and copied(top)):
                    other.append(rel)
                    continue
                mt = Mount("in", top + REAL_SUFFIX, top)
                if all(x.env != mt.env for x in mounts):
                    self.add_mount(mt)
                    mounts.append(mt)
                    added.append(mt.line())
                hit = (mt, self.src / top)
                ins.append(hit)
            mt, t = hit
            shown.append(f"{mt.env}/{p.relative_to(t).as_posix()}" if p != t else mt.env)
        self.ensure_links(mounts)
        return {"changed": changed, "in_env": shown, "added_mounts": added, "other": other}

    def real_env(self) -> dict:
        """Окружение для программы на настоящей установке: без подмены порта и путей среды."""
        env = dict(os.environ)
        for k in ("BB_VIRTUAL_SERIAL", "BB_PORT"):
            env.pop(k, None)
        shim = os.environ.get("BB_SHIM_DIR")
        parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep)
                 if p and p != shim and not self._inside(Path(p), self.root)]
        parts.append(str(self.src))
        env["PYTHONPATH"] = os.pathsep.join(parts)
        env["BB_REAL"] = "1"
        if shim:                 # обёртки pio/esptool симуляции — не для настоящей установки
            sb = os.path.join(shim, "simbin")
            env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if p != sb)
        return env

    def run_real(self, cmd: list[str], cwd: str | None = None) -> tuple[int, dict]:
        rel = "."
        if cwd and self._inside(Path(cwd), self.root):
            rel = os.path.relpath(cwd, self.root)
        wd = self.src / rel
        if not wd.is_dir():
            wd = self.src
        before = self.snapshot()
        env = self.real_env()
        shell = shutil.which("bash") or "/bin/sh"
        if not cmd:      # без команды — оболочка на настоящей установке, до exit
            env["PS1"] = r"[настоящая установка] \W$ "
            args = [shell, "--norc", "-i"] if shell.endswith("bash") else [shell, "-i"]
        else:            # через bash: работают source, cd, &&, |, переменные
            import shlex
            script = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
            args = [shell, "-c", script]
        code = subprocess.call(args, cwd=wd, env=env)
        return code, self.adopt_real_changes(before)

    # ---------------------------------------------------------- прогоны и сравнение
    def runs(self, limit: int = 300) -> list[dict]:
        """Папки с результатами (meta.json / results.json) в среде, включая …@real."""
        out = []
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=True):
            rel = os.path.relpath(dirpath, self.root)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirnames[:] = [d for d in dirnames if d not in SKIP_NAMES and d != "fig"] if depth < 6 else []
            if "meta.json" in filenames or "results.json" in filenames:
                relp = "" if rel == "." else rel.replace(os.sep, "/")
                out.append({"path": relp, "real": REAL_SUFFIX in relp,
                            "mtime": os.path.getmtime(dirpath), "title": _run_title(Path(dirpath))})
                dirnames[:] = []
            if len(out) >= limit:
                break
        out.sort(key=lambda r: -r["mtime"])
        return out

    def compare(self, a: str, b: str, cwd: str | None = None) -> dict:
        pa, pb = self.env_path(a, cwd), self.env_path(b, cwd)
        for p, n in ((pa, a), (pb, b)):
            if not p.is_dir():
                raise ValueError(f"{n}: нет такой папки в среде")
        rows = []
        names = sorted({f.name for f in pa.glob("*.json")} & {f.name for f in pb.glob("*.json")})
        for name in names:
            fa, fb = _flat(_load_json(pa / name)), _flat(_load_json(pb / name))
            for k in fa:
                if k not in fb or (name == "meta.json" and fa[k] == fb[k]):
                    continue
                va, vb = fa[k], fb[k]
                row = {"file": name, "key": k, "a": va, "b": vb}
                if isinstance(va, (int, float)) and isinstance(vb, (int, float)) \
                        and not isinstance(va, bool) and not isinstance(vb, bool):
                    row["diff"] = vb - va
                    row["rel"] = (vb - va) / abs(va) if va else None
                    if not math.isfinite(row["diff"]):
                        row.pop("diff"), row.pop("rel")
                rows.append(row)
        figs = sorted({f.relative_to(pa).as_posix() for f in pa.rglob("*") if f.suffix.lower() in (".png", ".svg", ".jpg")}
                      & {f.relative_to(pb).as_posix() for f in pb.rglob("*") if f.suffix.lower() in (".png", ".svg", ".jpg")})
        return {"a": self.rel_env(pa), "b": self.rel_env(pb), "rows": rows, "figs": figs,
                "only_a": sorted({f.name for f in pa.glob("*.json")} - set(names)),
                "only_b": sorted({f.name for f in pb.glob("*.json")} - set(names))}

    def info(self) -> dict:
        m = self.meta()
        return {"project": str(self.src), "env": str(self.root), "synced": m.get("synced"),
                "mounts": [x.as_dict() for x in self.mounts()], "log": self.log[-20:]}


def _same(a: Path, b: Path) -> bool:
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 16), fb.read(1 << 16)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def _load_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _flat(o, prefix="", out=None, depth=0):
    out = {} if out is None else out
    if isinstance(o, dict) and depth < 8:
        for k, v in o.items():
            _flat(v, f"{prefix}.{k}" if prefix else str(k), out, depth + 1)
    elif isinstance(o, list):
        if len(o) <= 8 and depth < 8:
            for i, v in enumerate(o):
                _flat(v, f"{prefix}[{i}]", out, depth + 1)
    elif isinstance(o, (int, float, str, bool)) or o is None:
        if isinstance(o, float) and not math.isfinite(o):
            o = str(o)                       # NaN/inf — строкой: в JSON для браузера их нет
        if not (isinstance(o, str) and len(o) > 120):
            out[prefix] = o
    return out


def _run_title(d: Path) -> str:
    m = _load_json(d / "meta.json")
    if isinstance(m, dict):
        bits = [str(m[k]) for k in ("mode", "bits", "fw", "firmware", "version") if k in m and not isinstance(m[k], (dict, list))]
        return " · ".join(bits)[:80]
    return ""


class MirrorDaemon:
    """Пока открыт терминал среды: раз в секунду переносит записанное в зеркала СРЕДА -> ПРОЕКТ."""

    def __init__(self, ws: Workspace, period: float = 1.0):
        self.ws, self.period = ws, period
        self.stop_ev = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="bb-mirror")
        self.thread.start()

    def _loop(self):
        while not self.stop_ev.wait(self.period):
            try:
                self.ws.push_mirrors()
            except Exception as e:  # не ронять сервер из-за одного файла
                self.ws._say(f"зеркало: {type(e).__name__}: {e}")

    def stop(self):
        self.stop_ev.set()
        try:
            self.ws.push_mirrors()
        except Exception:
            pass


# ------------------------------------------------------------------ команды в терминале: bb.py env …
COMMANDS = {
    "export_dir": "export_dir ПУТЬ_В_СРЕДЕ ПУТЬ_НА_КОМПЬЮТЕРЕ — скопировать папку/файл из среды (путь справа от корня проекта или абсолютный)",
    "mount_dir": "mount_dir ПУТЬ_В_СРЕДЕ ПУТЬ_НА_КОМПЬЮТЕРЕ — зеркало: всё, что пишется в папку среды, сразу копируется туда (строка в .mounts)",
    "unmount_dir": "unmount_dir ПУТЬ_В_СРЕДЕ — убрать связь из .mounts",
    "mounts": "mounts — показать связи среды с проектом",
    "real": "real КОМАНДА … — запустить на настоящей установке в папке проекта (через bash: real 'source env.sh && python3 -m pbit check'); "
            "real без команды — оболочка там до exit. Изменённые папки появятся в среде как ИМЯ@real",
    "compare_runs": "compare_runs ПАПКА_А ПАПКА_Б — сравнить два прогона (числа из *.json; удобнее — вкладка «Сравнение»)",
    "runs": "runs — прогоны в среде (папки с meta.json/results.json), и симуляции, и настоящие (@real)",
    "env_sync": "env_sync — подтянуть в среду изменения из папки проекта",
    "env_help": "env_help — эта справка",
}


def write_bin(dirpath: Path, python: str, bbpy: str) -> Path:
    b = dirpath / "bin"
    b.mkdir(parents=True, exist_ok=True)
    for name in COMMANDS:
        f = b / name
        text = f'#!/bin/sh\nBB_NO_AUTO_DEPS=1 exec "{python}" "{bbpy}" env {name} "$@"\n'
        if not f.exists() or f.read_text() != text:
            f.write_text(text)
            f.chmod(0o755)
    return b


def _fmt(v):
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


def cli(name: str, args: list[str]) -> int:
    ws = Workspace.from_env()
    cwd = os.getcwd()
    try:
        if name == "env_help":
            print("Среда:", ws.root, "\nПроект:", ws.src)
            for v in COMMANDS.values():
                print("  " + v)
            return 0
        if name == "export_dir":
            if len(args) != 2:
                print(COMMANDS[name], file=sys.stderr)
                return 2
            n, dp = ws.export(args[0], args[1], cwd)
            print(f"скопировано файлов: {n} → {dp}")
            return 0
        if name == "mount_dir":
            if len(args) != 2:
                print(COMMANDS[name], file=sys.stderr)
                return 2
            env_rel = ws.rel_env(ws.env_path(args[0], cwd))
            (ws.root / env_rel).mkdir(parents=True, exist_ok=True)
            ws.add_mount(Mount("out", env_rel, args[1]))
            n = ws.push_mirrors()
            print(f"{env_rel} -> {args[1]}   (записано в {ws.mounts_path()}; сейчас скопировано файлов: {n})")
            return 0
        if name == "unmount_dir":
            if len(args) != 1:
                print(COMMANDS[name], file=sys.stderr)
                return 2
            env_rel = ws.rel_env(ws.env_path(args[0], cwd))
            rm = ws.remove_mount(env_rel)
            print("убрано: " + "; ".join(rm) if rm else f"{env_rel}: связи нет")
            return 0
        if name == "mounts":
            ms = ws.mounts()
            print(f"Связи ({ws.mounts_path()}):" if ms else f"Связей нет ({ws.mounts_path()})")
            for mt in ms:
                print("  " + mt.line())
            return 0
        if name == "env_sync":
            st = ws.sync_from_project()
            print(_sync_text(st))
            return 0
        if name == "runs":
            for r in ws.runs():
                t = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["mtime"]))
                print(f"  {t}  {'настоящий ' if r['real'] else 'симуляция'}  {r['path']}  {r['title']}")
            return 0
        if name == "compare_runs":
            if len(args) != 2:
                print(COMMANDS[name], file=sys.stderr)
                return 2
            c = ws.compare(args[0], args[1], cwd)
            w = max([len(f"{r['file']}:{r['key']}") for r in c["rows"]] + [10])
            print(f"{'':{w}}  {'А: ' + c['a'][-28:]:>30}  {'Б: ' + c['b'][-28:]:>30}  {'Б−А':>10}  {'%':>7}")
            for r in c["rows"]:
                rel = r.get("rel")
                print(f"{r['file'] + ':' + r['key']:{w}}  {_fmt(r['a']):>30}  {_fmt(r['b']):>30}  "
                      f"{_fmt(r['diff']) if 'diff' in r else '':>10}  {f'{rel * 100:+.1f}' if rel is not None and 'diff' in r else '':>7}")
            if c["figs"]:
                print("графики в обоих:", ", ".join(c["figs"]), "— бок о бок на вкладке «Сравнение»")
            return 0
        if name == "real":
            if args:
                print(f"[настоящая установка] {ws.src} $ {' '.join(args)}", flush=True)
            else:
                print(f"[настоящая установка] оболочка в {ws.src}, настоящий порт; выход — exit", flush=True)
            code, res = ws.run_real(args, cwd)
            print(_real_text(res))
            return code
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"нет команды {name}", file=sys.stderr)
    return 2


def _sync_text(st: dict) -> str:
    parts = [f"новых {st['copied']}", f"обновлено {st['updated']}"]
    if st["removed"]:
        parts.append(f"удалено {st['removed']}")
    s = "Среда обновлена из проекта: " + ", ".join(parts)
    if st["conflicts"]:
        s += f"\n  изменены и в среде, и в проекте (версия среды сохранена как *.env-old): {', '.join(st['conflicts'][:10])}"
    if st["big"]:
        s += f"\n  не скопированы (больше {MAX_FILE >> 20} МБ): {', '.join(st['big'][:10])}"
    if st.get("created_mounts"):
        s += "\n  создан .mounts: " + "; ".join(st["created_mounts"])
    if st.get("links"):
        s += "\n  папки проекта в среде: " + ", ".join(st["links"])
    return s


def _real_text(res: dict) -> str:
    if not res["changed"]:
        return "[настоящая установка] в папке проекта ничего не изменилось"
    s = f"[настоящая установка] изменено файлов: {len(res['changed'])}"
    if res["added_mounts"]:
        s += "\n  новые связи в .mounts: " + "; ".join(res["added_mounts"])
    tops = sorted({"/".join(p.split("/")[:3]) for p in res["in_env"]})
    if tops:
        s += "\n  в среде: " + ", ".join(tops[:10])
    if res["other"]:
        s += "\n  в корне проекта: " + ", ".join(res["other"][:10])
    return s

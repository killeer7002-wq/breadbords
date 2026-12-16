"""Подкоманды bb.py для симуляции.

  sim         FILE [-t 5ms] [--dac ESP/ESP:IO25=126 ...] [--probe NET|P1/R1|P1.OUT ...] [--csv OUT] [--psd]
              прогнать схему и напечатать сводку по цепям/щупам (и записать CSV)
  sim-serial  FILE [--link /tmp/ttyPBIT] [--esp ESP/ESP]
              виртуальная ESP32 с прошивкой bench на псевдотерминале: в другом окне
              python3 -m pbit --port /tmp/ttyPBIT measure 1 2
  sim-shell   FILE --cwd ПАПКА [-c КОМАНДА]
              виртуальный стенд и оболочка в папке проекта; Python-программы видят порт как /dev/ttyUSB*
  sim-params  FILE [--part P1/Q1]      итоговые параметры физики каждой детали
"""
from __future__ import annotations

import argparse
import json
import sys

from ..sim.units import parse_value


def _time(s):
    s = str(s).strip().replace("мс", "ms").replace("мкс", "us")
    for suf, k in (("ms", 1e-3), ("us", 1e-6), ("s", 1.0)):
        if s.endswith(suf):
            return float(s[: -len(suf)].replace(",", ".")) * k
    return float(s.replace(",", ".")) * 1e-3


def _dac(items):
    out = {}
    for it in items or []:
        key, _, rest = it.partition(":")
        pin, _, code = rest.partition("=")
        out.setdefault(key, {})[pin] = int(code)
    return out


def _probe_item(p):
    if "/" in p:
        return {"part": p}
    if "." in p:
        return {"port": p}
    if ":" in p:
        return {"hole": p}
    return {"net": p}


def cmd_sim(a) -> int:
    from . import adapt
    from .session import Run
    import numpy as np
    s, boards = adapt.load(a.file)
    run = Run(s, boards, dac=_dac(a.dac), sim_over=json.loads(a.sim) if a.sim else None)
    for w in run.c.warnings:
        print("внимание:", w, file=sys.stderr)
    T = _time(a.time)
    import time
    t0 = time.time()
    run.simulate(T)
    print(f"симулировано {T * 1e3:g} мс за {time.time() - t0:.1f} с (узлов {run.c.engine.n}, шаг {run.c.engine.dt * 1e6:g} мкс)")
    items = [_probe_item(p) for p in a.probe] if a.probe else [{"net": n} for n in run.c.nets]
    traces = run.traces(items, max_points=10**9, spectrum=a.psd)
    for tr in traces:
        st = tr["stats"]
        extra = f"  P(1)={st['p1']:.3f}  τ≈{st['tau_us'] or 0:.1f} мкс" if tr["unit"] == "лог" else ""
        print(f"{tr['title']:<44} {tr['unit']:>3}  ср {st['mean']:+.5g}  σ {st['std']:.4g}  "
              f"мин {st['min']:+.4g}  макс {st['max']:+.4g}{extra}")
    if a.csv:
        cols = ["t"] + [tr["id"] for tr in traces]
        data = np.column_stack([run.tt] + [np.asarray(tr["y"]) for tr in traces])
        np.savetxt(a.csv, data, delimiter=",", header=",".join(cols), comments="", fmt="%.7g")
        print("записано:", a.csv)
    if a.psd:
        for tr in traces:
            if tr.get("psd"):
                f, p = np.array(tr["psd"]["f"]), np.array(tr["psd"]["p"])
                for fx in (100, 1e3, 1e4, 1e5):
                    i = int(np.argmin(abs(f - fx)))
                    print(f"  {tr['id']}: {f[i]:8.0f} Гц  {np.sqrt(p[i]) * 1e6:9.3f} мкВ/√Гц")
    return 0


def cmd_serial(a) -> int:
    from . import adapt
    from .session import Run
    from .esp import VirtualESP32
    from .vserial import PtyPort
    import time
    s, boards = adapt.load(a.file)
    run = Run(s, boards, sim_over=json.loads(a.sim) if a.sim else None)
    v = VirtualESP32(run.c, a.esp, pins_header=a.pins_header)     # считает рабочую точку → проверки питания
    for w in run.c.warnings:
        print("внимание:", w, file=sys.stderr)

    def log(cmd, resp):
        if a.verbose:
            head = resp[0] if resp else ""
            more = f" (+{len(resp) - 1} строк)" if len(resp) > 1 else ""
            print(f"[t={run.c.engine.t * 1e3:10.3f} мс] {cmd:<24} → {head[:100]}{more}", flush=True)

    port = PtyPort(v, link=a.link, echo_log=log)
    pins = v.pins
    print(f"Виртуальная ESP32 (прошивка {v.ready_line.split()[1]}) на порту {port.name}")
    print(f"  ЦАП: GPIO{pins['dac_a']}, GPIO{pins['dac_b']}; выходы битов: GPIO{pins['out_a']}, GPIO{pins['out_b']}"
          + (f" (из {a.pins_header})" if a.pins_header else " (параметры fw_* у ESP32)"))
    print(f"  например:  python3 -m pbit --port {port.name} measure 1 2 --quick")
    print(f"  или оболочка, где порт виден как /dev/ttyUSB*:  bb.py sim-shell {a.file} --cwd ПАПКА_ПРОЕКТА")
    print("Остановить: Ctrl+C")
    try:
        while True:
            time.sleep(5)
            if a.verbose:
                continue
            c = v.counters
            print(f"\rкоманд {c['commands']}, виртуальное время {c['virtual_s']:.2f} с, счёт {c['cpu_s']:.1f} с   ",
                  end="", flush=True)
    except KeyboardInterrupt:
        print("\nостановлен")
    finally:
        port.close()
    return 0


def cmd_shell(a) -> int:
    """Виртуальный стенд + оболочка в папке проекта, как на настоящей установке."""
    import os
    import subprocess
    from . import adapt
    from .session import Run
    from .esp import VirtualESP32
    from .vserial import PtyPort
    from .term import shell_env
    cwd = os.path.abspath(os.path.expanduser(a.cwd))
    if not os.path.isdir(cwd):
        print(f"нет такой папки: {cwd}", file=sys.stderr)
        return 2
    s, boards = adapt.load(a.file)
    run = Run(s, boards, sim_over=json.loads(a.sim) if a.sim else None)
    v = VirtualESP32(run.c, a.esp, pins_header=a.pins_header)     # считает рабочую точку → проверки питания
    for w in run.c.warnings:
        print("внимание:", w, file=sys.stderr)
    port = PtyPort(v, link=a.link)
    ws = daemon = None
    if not a.no_env:
        from .workspace import Workspace, MirrorDaemon, _sync_text
        ws = Workspace(cwd)
        print(_sync_text(ws.sync_from_project()))
        daemon = MirrorDaemon(ws)
        cwd = str(ws.root)
        print(f"Среда (копия проекта, сюда пишут программы): {cwd}; справка по командам среды: env_help")
    env = shell_env(port.path, cwd, ws)
    shell = os.environ.get("SHELL", "/bin/bash")
    env["TERM"] = os.environ.get("TERM", "xterm")
    print(f"Виртуальная ESP32 на {port.path} (симлинк {port.name}); папка проекта {cwd}")
    print("Программы на Python найдут порт как /dev/ttyUSB*; путь также в $BB_PORT. Выход из оболочки: exit")
    try:
        if a.command:
            return subprocess.call(a.command, cwd=cwd, env=env, shell=True)
        if shell.endswith("bash"):
            env["PS1"] = env.get("PS1") or r"[стенд-сим] \W$ "
            return subprocess.call([shell, "--norc", "-i"], cwd=cwd, env=env)
        return subprocess.call([shell], cwd=cwd, env=env)
    finally:
        port.close()
        if daemon:
            daemon.stop()


def cmd_params(a) -> int:
    from . import adapt
    from .circuit import Circuit
    s, boards = adapt.load(a.file)
    parts, sim, _ = adapt.parts_of(s, boards)
    c = Circuit(parts, sim)
    for key, el in c.elements.items():
        if a.part and key != a.part:
            continue
        print(f"{key} ({el.kind}{', ' + el.part.get('model') if el.part.get('model') else ''})")
        for k, v in el.params.items():
            print(f"    {k:<16} {v}")
    for w in c.warnings:
        print("внимание:", w)
    return 0


def add_commands(sub):
    p = sub.add_parser("sim", help="физическая симуляция схемы, сводка и CSV")
    p.add_argument("file")
    p.add_argument("-t", "--time", default="5ms", help="сколько симулировать: 5ms, 200us, 0.1s")
    p.add_argument("--dac", nargs="*", help="коды ЦАП: ESP/ESP:IO25=126")
    p.add_argument("--probe", nargs="*", help="цепь (N003), деталь (P1/Q1), выход (P1.OUT) или отверстие (P1:g17)")
    p.add_argument("--sim", help='настройки симуляции JSON, например \'{"dt_us": 0.25, "seed": 3}\'')
    p.add_argument("--csv", help="записать все отсчёты в CSV")
    p.add_argument("--psd", action="store_true", help="напечатать спектральную плотность шума")
    p.set_defaults(fn=cmd_sim)
    p = sub.add_parser("sim-serial", help="виртуальная ESP32 (прошивка bench) на псевдотерминале")
    p.add_argument("file")
    p.add_argument("--link", default="/tmp/ttyPBIT", help="симлинк на порт (по умолчанию /tmp/ttyPBIT)")
    p.add_argument("--esp", default=None, help="какая ESP32 (Экз/Деталь), если их несколько")
    p.add_argument("--sim", help="настройки симуляции JSON")
    p.add_argument("--pins-header", help="взять номера выводов из .h прошивки (PIN_DAC_A, PIN_OUT_A, ...)")
    p.add_argument("-v", "--verbose", action="store_true", help="печатать каждую команду")
    p.set_defaults(fn=cmd_serial)
    p = sub.add_parser("sim-shell", help="виртуальный стенд и оболочка в папке проекта (порт виден как /dev/ttyUSB*)")
    p.add_argument("file")
    p.add_argument("--cwd", default=".", help="папка проекта, который запускаем (по умолчанию текущая)")
    p.add_argument("-c", "--command", help="выполнить одну команду вместо интерактивной оболочки")
    p.add_argument("--link", default="/tmp/ttyPBIT")
    p.add_argument("--esp", default=None)
    p.add_argument("--sim", help="настройки симуляции JSON")
    p.add_argument("--pins-header", help="номера выводов из .h прошивки")
    p.add_argument("--no-env", action="store_true", help="работать прямо в папке проекта, без среды-копии")
    p.set_defaults(fn=cmd_shell)
    p = sub.add_parser("env", help="команды виртуальной среды (в её терминале: export_dir, mount_dir, real, …)")
    p.add_argument("name")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.set_defaults(fn=lambda a: __import__("bbkit.sim.workspace", fromlist=["cli"]).cli(a.name, a.args or []))
    p = sub.add_parser("sim-params", help="итоговые параметры физики деталей")
    p.add_argument("file")
    p.add_argument("--part")
    p.set_defaults(fn=cmd_params)

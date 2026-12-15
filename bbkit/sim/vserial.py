"""Виртуальный последовательный порт (псевдотерминал) для виртуальной ESP32.

Программа на компьютере открывает его как настоящий порт стенда, например

    python3 -m pbit --port /tmp/ttyPBIT measure 3 7

и разговаривает с VirtualESP32 теми же командами, что с ESP32 по USB. Работает в Linux и macOS.
"""
from __future__ import annotations

import os
import threading
import time


class PtyPort:
    def __init__(self, vesp, link: str | None = None, echo_log=None):
        import tty
        self.v = vesp
        self.master, self.slave = os.openpty()
        tty.setraw(self.master)
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        self.link = None
        if link:
            try:
                if os.path.islink(link) or os.path.exists(link):
                    os.remove(link)
                os.symlink(self.path, link)
                self.link = link
            except OSError:
                self.link = None
        self.echo_log = echo_log
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="pbit-sim-pty")
        self.thread.start()

    @property
    def name(self) -> str:
        return self.link or self.path

    def _write(self, data: bytes):
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.master, view)
            except BlockingIOError:
                time.sleep(0.001)
                continue
            view = view[n:]

    def _loop(self):
        import select
        buf = b""
        self._write((self.v.ready_line + "\n").encode())
        while not self._stop.is_set():
            r, _, _ = select.select([self.master], [], [], 0.2)
            if not r:
                continue
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                time.sleep(0.05)
                continue
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode(errors="replace").strip("\r ")
                if not text:
                    continue
                resp = self.v.handle(text)
                if self.echo_log:
                    self.echo_log(text, resp)
                if resp:
                    self._write(("\n".join(resp) + "\n").encode())

    def close(self):
        self._stop.set()
        self.thread.join(timeout=1)
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass
        if self.link:
            try:
                os.remove(self.link)
            except OSError:
                pass

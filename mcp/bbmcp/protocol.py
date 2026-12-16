"""Минимальный MCP-сервер поверх stdio (JSON-RPC 2.0, по одному сообщению на строку).

Без сторонних пакетов: реализованы initialize, ping, tools/list, tools/call.
Спецификация: https://modelcontextprotocol.io/specification
"""
from __future__ import annotations

import json
import sys
import traceback
from dataclasses import dataclass
from typing import Any, Callable

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


class ToolError(Exception):
    """Ошибка, которую нужно показать модели как результат инструмента (isError=true)."""


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    fn: Callable[[dict], Any]
    read_only: bool = False

    def as_dict(self) -> dict:
        d = {"name": self.name, "description": self.description, "inputSchema": self.schema}
        d["annotations"] = {"readOnlyHint": self.read_only, "destructiveHint": False}
        return d


def _content(result: Any) -> list[dict]:
    """Результат инструмента → список блоков MCP. Строка → text, dict/list → JSON,
    {"_mcp_content": [...]} → как есть (так возвращаются картинки)."""
    if isinstance(result, dict) and "_mcp_content" in result:
        return result["_mcp_content"]
    if isinstance(result, str):
        return [{"type": "text", "text": result}]
    return [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)}]


class Server:
    def __init__(self, name: str, version: str, instructions: str = ""):
        self.name, self.version, self.instructions = name, version, instructions
        self.tools: dict[str, Tool] = {}

    def tool(self, name: str, description: str, schema: dict, read_only: bool = False):
        def deco(fn):
            self.tools[name] = Tool(name, description, schema, fn, read_only)
            return fn
        return deco

    # ------------------------------------------------------------ обработка
    def handle(self, msg: dict) -> dict | None:
        mid = msg.get("id")
        method = msg.get("method")
        if method is None:  # ответ на наш запрос — мы их не шлём
            return None
        is_notification = "id" not in msg
        try:
            result = self._dispatch(method, msg.get("params") or {})
        except _RpcError as e:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": e.code, "message": e.message}}
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def _dispatch(self, method: str, params: dict):
        if method == "initialize":
            want = params.get("protocolVersion")
            ver = want if want in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            res = {"protocolVersion": ver,
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": self.name, "version": self.version}}
            if self.instructions:
                res["instructions"] = self.instructions
            return res
        if method == "ping":
            return {}
        if method.startswith("notifications/"):
            return None
        if method == "tools/list":
            return {"tools": [t.as_dict() for t in self.tools.values()]}
        if method == "tools/call":
            name = params.get("name")
            t = self.tools.get(name)
            if t is None:
                raise _RpcError(-32602, f"нет инструмента {name!r}")
            args = params.get("arguments") or {}
            try:
                out = t.fn(args)
                return {"content": _content(out), "isError": False}
            except ToolError as e:
                return {"content": [{"type": "text", "text": f"Ошибка: {e}"}], "isError": True}
            except Exception as e:  # noqa: BLE001 — модель должна увидеть причину
                tb = traceback.format_exc(limit=3)
                print(tb, file=sys.stderr)
                return {"content": [{"type": "text", "text": f"Ошибка {type(e).__name__}: {e}"}],
                        "isError": True}
        if method in ("resources/list", "prompts/list"):
            return {method.split("/")[0]: []}
        raise _RpcError(-32601, f"метод не поддерживается: {method}")

    # ------------------------------------------------------------ stdio
    def run_stdio(self):
        stdin = sys.stdin.buffer
        out = sys.stdout.buffer
        for raw in stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as e:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(e)}}
            else:
                if isinstance(msg, list):  # batch (старые версии протокола)
                    resp = [r for r in (self.handle(m) for m in msg) if r is not None] or None
                else:
                    resp = self.handle(msg)
            if resp is not None:
                out.write(json.dumps(resp, ensure_ascii=False).encode("utf-8") + b"\n")
                out.flush()


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message

"""Minimal MCP server (JSON-RPC 2.0 over stdio) exposing the FlowCast tools.

Dependency-free on purpose: it implements `initialize`, `tools/list` and
`tools/call`, which is enough for MCP clients to discover and call the planning
tools. Run with ``flowcast mcp``.
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import __version__
from .tools import PlanningSession, build_tools, call_tool, mcp_tool_specs

PROTOCOL_VERSION = "2025-06-18"


class MCPServer:
    def __init__(self, session: PlanningSession):
        self.tools = build_tools(session)

    def handle(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method, rid = req.get("method"), req.get("id")
        if rid is None:  # notification, e.g. notifications/initialized
            return None
        result: dict[str, Any]
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "flowcast", "version": __version__},
            }
        elif method == "tools/list":
            result = {"tools": mcp_tool_specs(self.tools)}
        elif method == "tools/call":
            params = req.get("params") or {}
            out = call_tool(self.tools, params.get("name", ""), params.get("arguments"))
            result = {
                "content": [{"type": "text", "text": json.dumps(out, default=str)}],
                "isError": "error" in out,
            }
        elif method == "ping":
            result = {}
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def serve(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                resp = self.handle(json.loads(line))
            except json.JSONDecodeError:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            if resp is not None:
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()

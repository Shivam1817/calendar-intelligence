"""Minimal MCP-compatible JSON-RPC server (stdio + HTTP handled in main.py).

Tools are allowlisted (see tools.TOOLS). Unknown tools are denied and audited.
Run standalone:  python -m app.mcp_server   (reads JSON-RPC lines on stdin)
"""
import json
import sys

from .db import SessionLocal
from .tools import TOOLS, call_tool


def handle(db, payload: dict):
    method = payload.get("method", "")
    req_id = payload.get("id")
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": [
            {"name": n, "description": f"Calendar Intelligence tool: {n}"} for n in TOOLS]}}
    if method == "tools/call":
        params = payload.get("params") or {}
        result = call_tool(db, params.get("name", ""), params.get("arguments") or {})
        return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [
            {"type": "text", "text": json.dumps(result, default=str)}]}}
    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


def main():
    db = SessionLocal()
    for line in sys.stdin:
        line = line.strip()
        if line:
            print(json.dumps(handle(db, json.loads(line))), flush=True)


if __name__ == "__main__":
    main()

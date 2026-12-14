"""Native stdio MCP entry point. The host may start it before the launcher."""

import json
import sys
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from tools.agent_bridge import rpc


def forward(msg, session_file):
    # Resolve each call afresh so a host process survives launcher restarts.
    try:
        url = urlsplit(json.loads(session_file.read_text("utf8")))
        if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port or not url.path.startswith("/mcp/"):
            raise ValueError
        conn = HTTPConnection("127.0.0.1", url.port, timeout=30)
        try:
            conn.request("POST", url.path, json.dumps(msg).encode(), {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError
            return json.load(response)
        finally:
            conn.close()
    except (OSError, HTTPException, ValueError, TypeError, AttributeError):
        text = "无法连接 ArkHarness。请打开启动器，在 MCP 页复制 Prompt 后重新读取局面。"
        return {"jsonrpc": "2.0", "id": msg["id"],
                "result": {"isError": True, "content": [{"type": "text", "text": text}]}}


def main(session_file=ROOT / "config/agent-session.json"):
    for line in sys.stdin.buffer:
        try:
            msg = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            if not isinstance(msg, dict) or not isinstance(msg.get("params", {}), dict):
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
            elif "id" not in msg:
                continue
            elif msg.get("method") == "tools/call":
                reply = forward(msg, session_file)
            else:
                reply = rpc(msg, None)
        sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()

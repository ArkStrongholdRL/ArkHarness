"""Decision backend interface, local policy inference backend, and MCP adapter hook."""

import json
import shlex
import subprocess
import time
import urllib.request
from pathlib import Path

import numpy as np

from .encode.encoder import ACT, Ctx, Encoder
from .execution import mask_unverified_prep_actions
from .ledger import Retry, Stop
from .policy import CKPT, Policy


from .adapters.contract import DecisionBackend


from .adapters.local import LocalPolicyBackend


class McpDecisionBackend(DecisionBackend):
    """External / MCP decision backend supporting stdio MCP servers, HTTP JSON-RPC, or a Python callback."""

    def __init__(self, handler=None, *, command: str | None = None, url: str | None = None,
                 tool: str = "decide_action", newsim: bool = False):
        self.handler = handler
        self.command = command
        self.url = url
        self.tool = tool or "decide_action"
        self.newsim = newsim
        self.enc = None
        self._proc = None
        self._rpc_id = 0

    def configure(self, gd) -> None:
        self.enc = Encoder(gd)

    def probe_info(self) -> dict:
        transport = ("callback" if self.handler is not None else
                     "stdio" if self.command else "http" if self.url else "unconfigured")
        return {"backend": "mcp", "transport": transport, "tool": self.tool,
                "configured": transport != "unconfigured"}

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    def _ensure_stdio(self):
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        args = shlex.split(self.command, posix=False)
        self._proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1,
        )
        init_req = {
            "jsonrpc": "2.0", "id": self._next_id(), "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "ArkHarness", "version": "1.0"}},
        }
        self._proc.stdin.write(json.dumps(init_req, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        self._read_rpc_response(init_req["id"])
        self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self._proc.stdin.flush()
        return self._proc

    def _read_rpc_response(self, expected_id: int) -> dict:
        while True:
            line = self._proc.stdout.readline()
            if not line:
                err = self._proc.stderr.read().strip() if self._proc.stderr else ""
                raise Stop(f"MCP stdio server exited unexpectedly: {err or 'EOF'}")
            msg = json.loads(line)
            if msg.get("id") == expected_id:
                if "error" in msg:
                    raise Stop(f"MCP RPC error: {msg['error']}")
                return msg.get("result") or {}

    def _call_mcp_tool(self, payload: dict) -> dict | int:
        if self.handler is not None:
            return self.handler(payload)
        rpc_body = {
            "jsonrpc": "2.0", "id": self._next_id(), "method": "tools/call",
            "params": {"name": self.tool, "arguments": payload},
        }
        if self.command:
            proc = self._ensure_stdio()
            proc.stdin.write(json.dumps(rpc_body, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            result = self._read_rpc_response(rpc_body["id"])
        elif self.url:
            data = json.dumps(rpc_body, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(self.url, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                msg = json.loads(resp.read().decode("utf-8"))
            if "error" in msg:
                raise Stop(f"MCP HTTP error: {msg['error']}")
            result = msg.get("result") or {}
        else:
            raise Stop("MCP backend selected: configure live.mcp_command, live.mcp_url, or mcp_handler")
        if "structuredContent" in result and result["structuredContent"] is not None:
            return result["structuredContent"]
        for item in result.get("content") or ():
            if item.get("type") == "text" and item.get("text"):
                text = item["text"].strip()
                try:
                    return json.loads(text)
                except ValueError:
                    return {"action": text}
        return result

    def _legal_actions(self, st: dict, ctx: Ctx, only: slice | None):
        if self.enc is None:
            return [], None
        obs = np.zeros(self.enc.dim, np.float32)
        _, mask = self.enc.encode(st, ctx, obs)
        if ctx.kind == "prep" and only is None:
            mask_unverified_prep_actions(mask, st["self"])
        if only is not None:
            allowed = np.zeros_like(mask)
            allowed[only] = mask[only]
            mask = allowed
            if not mask.any():
                raise Stop("No visible reward can be taken")
        legal = [{"id": int(i), "name": self.action_name(int(i))} for i in np.nonzero(mask)[0]]
        return legal, mask

    def _resolve_action(self, result, legal: list[dict]) -> int:
        if isinstance(result, int):
            return result
        if isinstance(result, dict):
            if "actionId" in result and result["actionId"] is not None:
                return int(result["actionId"])
            name = result.get("action")
            if isinstance(name, str):
                by_name = {item["name"]: item["id"] for item in legal}
                if name in by_name:
                    return by_name[name]
                for i in range(self.enc.A if self.enc is not None else 256):
                    if self.action_name(i) == name:
                        return i
        raise Stop(f"MCP tool {self.tool!r} returned invalid action: {result!r}")

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def decide(self, st: dict, kind: str, *, ctx: Ctx, preview, sc, state, acting: bool, save,
               telemetry=None, overrides: bool = False, preferred_fn=None,
               only: slice | None = None, selected_uid: str | None = None):
        failed_layers = [b["bondId"] for b in (st["self"].get("bonds") or []) if b.get("layerReadFailed")]
        if failed_layers:
            raise Retry(f"Unverified bond layers: {', '.join(failed_layers)}")
        t0 = time.perf_counter()
        legal, mask = self._legal_actions(st, ctx, only)
        if kind == "prep" and only is None and preferred_fn is not None and mask is not None:
            preferred = preferred_fn(st, mask)
            if preferred is not None:
                return int(preferred), {
                    "screen": kind, "round": st["match"]["round"], "decision": "buy income doll",
                    "action": self.action_name(int(preferred)), "actionId": int(preferred),
                    "itemUid": selected_uid, "backend": "mcp",
                    "legal": [item["name"] for item in legal], "state": st,
                    "inferMs": round((time.perf_counter() - t0) * 1000, 1),
                }
        payload = {
            "screen": kind,
            "round": st["match"]["round"],
            "state": st,
            "ctx": ctx.__dict__,
            "legalActions": legal,
            "selectedUid": selected_uid,
            "only": [only.start, only.stop] if only is not None else None,
        }
        result = self._call_mcp_tool(payload)
        action = self._resolve_action(result, legal)
        if mask is not None and not (0 <= action < len(mask) and mask[action]):
            raise Stop(f"MCP tool {self.tool!r} chose illegal action {action} ({self.action_name(action)})")
        row = {
            "screen": kind,
            "round": st["match"]["round"],
            "decision": kind,
            "action": self.action_name(action),
            "actionId": action,
            "itemUid": selected_uid,
            "backend": "mcp",
            "legal": [item["name"] for item in legal],
            "state": st,
            "inferMs": round((time.perf_counter() - t0) * 1000, 1),
        }
        return action, row


def create_decision_backend(policy: Policy | None = None, *, backend: str = "local",
                            mcp_handler=None, mcp_command: str | None = None,
                            mcp_url: str | None = None, mcp_tool: str = "decide_action",
                            newsim: bool = False) -> DecisionBackend:
    if backend == "mcp":
        return McpDecisionBackend(mcp_handler, command=mcp_command, url=mcp_url,
                                  tool=mcp_tool, newsim=newsim)
    if policy is None:
        raise Stop("Local policy backend requires a Policy checkpoint")
    from .strong import StrongBackend, StrongPolicy
    if isinstance(policy, StrongPolicy):
        return StrongBackend(policy)
    return LocalPolicyBackend(policy)

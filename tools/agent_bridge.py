"""Local MCP endpoint for an agent that pulls decisions from the desktop launcher."""

import json
from pathlib import Path
import secrets
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from harness.adapters.mcp.backend import decode
from harness.adapters.mcp.analysis import ANALYSIS_TOOLS, inspect_catalog
from harness.core.errors import Stop
from tools.guide_rag.guide_mcp import DECISIONS, PLAYBOOK, TOOLS, call, local_index


def decision_client(url, who=" Agent "):
    """Only the game worker gets the private, per-run producer URL."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def decide(payload):
        if "waitForAgent" in payload:
            print(f"等待{who}接入，尚未操作游戏…", flush=True)
        elif "lineupReply" not in payload:
            print(f"等待{who}决策…", flush=True)
        request = urllib.request.Request(
            url, json.dumps(payload, ensure_ascii=False).encode(), {"Content-Type": "application/json"}
        )
        try:
            # The bridge owns the decision deadline and wakes this request on stop.
            with opener.open(request, timeout=None) as response:
                result = json.load(response)
        except (OSError, ValueError) as error:
            raise Stop("与启动器的决策连接已断开。") from error
        if "error" in result:
            raise Stop(result["error"])
        return result

    return decide


def agent_tools():
    yield from ANALYSIS_TOOLS
    yield {
        "name": "next_decision",
        "description": "读取待决策局面。先看 brief 的资金、整店合金机会、手牌空间和盟约进度，延续本轮运营计划。idle 表示等待用户在启动器操作。可用 wait=20 等待首个或下一个决策。",
        "inputSchema": {
            "type": "object",
            "properties": {"wait": {"type": "integer", "minimum": 0, "maximum": 20},
                           "after": {"type": "string", "description": "已收到的 decisionId，等待下一条。"}},
        },
    }
    for item in TOOLS:
        if item not in DECISIONS:
            yield item
            continue
        schema = item["inputSchema"]
        yield {
            **item,
            "description": item["description"].split("。")[0] + "。提交本次决策，由游戏执行。",
            "inputSchema": {
                **schema,
                "properties": {**schema["properties"], "decisionId": {"type": "string"}},
                "required": [*schema["required"], "decisionId"],
            },
        }


class Bridge:
    def __init__(self, session_file=None, who=" Agent "):
        self.who = who
        self.first_decision = False
        self.failure = None
        self.session_file = session_file
        self.changed = threading.Condition()
        self.lineup = None
        self.pending = self.answer = self.worker_path = None
        self.closed = False
        self.ended = False
        self.last_contact = 0
        self.path = "/mcp/" + secrets.token_urlsafe(24)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.bridge = self
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True).start()

    @property
    def connected(self):
        return bool(self.last_contact and not self.ended and time.monotonic() - self.last_contact < 45)

    def _write_session(self):
        if self.session_file:
            self.session_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.session_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.base + self.path), encoding="utf8")
            tmp.replace(self.session_file)

    def prompt(self):
        self._write_session()
        with self.changed:
            if self.ended:
                self.ended = False
                self.failure = None
                self.last_contact = 0
        return self.connection_prompt()

    @staticmethod
    def connection_prompt():
        python = Path(sys.executable)
        if python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        script = Path(__file__).with_name("agent_mcp.py").resolve()
        args = ["-I", "-B", "-X", "utf8", "-u", str(script)]
        command = " ".join("'" + arg.replace("'", "''") + "'" for arg in [str(python), *args])
        config = {"mcpServers": {"arkharness": {"command": str(python), "args": args}}}
        return f"""请作为我的 ArkHarness 卫戍协议决策 Agent 持续参与本局。先在当前宿主的原生 MCP 工具列表中查找 arkharness 的 next_decision，已挂载就直接使用。
仅在未挂载时，按当前宿主选择一种方式注册本机 MCP 服务，已有配置不要重复添加。以下命令用于 PowerShell。
Codex：codex mcp add arkharness -- {command}
Claude Code：claude mcp add --transport stdio --scope user arkharness '--' {command}
其他支持 mcpServers 的客户端：{json.dumps(config, ensure_ascii=False)}
注册后刷新工具列表。若需新会话或缺少权限，请告诉我并暂停。不要用 curl、脚本或交互终端代替原生工具，不要直接操作模拟器。
我在启动器开始、继续或停止对局。你从单人 R0 的盟约组、指挥官和自选编队开始决策，Harness 负责界面操作。
先调用 next_decision(wait=20)。idle 表示我还没在启动器启动对局，starting 或 waiting 表示尚无待决策局面。这三种状态都继续用 next_decision(wait=20) 等待。遇到错误请报告原因，ended 或我要求停止时结束。
收到 decisionId 后按以下规则决策。
{PLAYBOOK}

不熟悉的干员、盟约、敌人、装备可按中文名或目录 ID 调用 inspect_operator、inspect_bond、inspect_enemy、inspect_item。
普通回合有敌情时，可用 evaluate_lineup 辅助判断换人或买卖组合。它只模拟当前一战，无法衡量刷新、升店、留对子或后续成型的价值。省略 plans 只评估现状，不能据此断言没有更好的方案。传 plans 时用当前 decisionId 和最多三组合法买卖 actionId。

每次只提交一个动作，并附当前 decisionId。choose_action 的 actionId 必须来自本次 legalActions。未受限的 prep 阶段才可使用 move、equip、destroy、ready。提交成功后用 next_decision(wait=20, after=刚提交的decisionId) 等待下一步。决策失效时重新读取局面，不要重复提交。"""

    def start(self):
        self._write_session()
        with self.changed:
            self.ended = False
            self.failure = None
            self.first_decision = False
            self.first_delivered = False
            self.last_contact = 0
            self.worker_path = "/worker/" + secrets.token_urlsafe(24)
            self.changed.notify_all()
            return self.base + self.worker_path

    def end(self, failure=None):
        with self.changed:
            self.failure = failure
            self.ended = True
            self.worker_path = self.pending = self.answer = self.lineup = None
            self.changed.notify_all()

    def close(self):
        self.closed = True
        self.end()
        if self.session_file:
            try:
                if self.session_file.read_text("utf8") == json.dumps(self.base + self.path):
                    self.session_file.unlink()
            except OSError:
                pass
        self.server.shutdown()
        self.server.server_close()

    def publish(self, path, payload):
        with self.changed:
            if path != self.worker_path:
                return {"error": "Agent 对局已停止。"}
            if payload.get("waitForAgent"):
                self.changed.wait_for(lambda: self.worker_path != path or self.connected)
                return {"started": self.worker_path == path}
            if "lineupReply" in payload:
                if not self.lineup or self.lineup["id"] != payload["lineupReply"]:
                    return {"error": "推演请求已失效。"}
                self.lineup["reply"] = payload
                self.lineup = None
                self.changed.notify_all()
            else:
                if self.pending:
                    return {"error": "已有待处理决策。"}
                self.pending = {**payload, "decisionId": secrets.token_hex(8)}
                self.first_decision = True
                self.changed.notify_all()
                self.changed.wait_for(lambda: self.first_delivered or self.worker_path != path)
                self.deadline = time.monotonic() + 180
            # Return a read-only job over the worker's existing long poll. Its
            # reply resumes this same decision without extending the deadline.
            self.changed.wait_for(lambda: self.answer is not None or self.worker_path != path or self.lineup,
                                  max(0, self.deadline - time.monotonic()))
            if self.worker_path != path:
                return {"error": "Agent 对局已停止。"}
            if self.lineup and not self.answer:
                return {"lineupRequest": self.lineup["id"], "plans": self.lineup["plans"]}
            answer = self.answer
            self.answer = self.pending = self.lineup = None
            self.changed.notify_all()
            return answer or {"error": f"等待{self.who}决策超时，请确认{self.who}已连接。"}

    def invoke(self, name, args):
        if name == "next_decision":
            with self.changed:
                path = self.worker_path
                self.last_contact = time.monotonic()
                self.changed.notify_all()

                def available():
                    return self.pending and not self.answer and self.pending["decisionId"] != args.get("after")

                self.changed.wait_for(
                    lambda: available() or self.closed or self.ended or self.worker_path != path,
                    max(0, min(20, int(args.get("wait", 0)))),
                )
                if available():
                    self.first_delivered = True
                    self.changed.notify_all()
                    return self.pending
                if self.closed or self.ended:
                    if self.failure:
                        return {"status": "ended", "error": self.failure}
                    return {"status": "ended"}
                if not self.worker_path:
                    return {"status": "idle", "next": "next_decision", "wait": 20}
                return {"status": "waiting" if self.first_decision else "starting"}
        if name == "evaluate_lineup":
            with self.changed:
                pending = self.pending
                if not pending or self.answer or pending["decisionId"] != args.get("decisionId"):
                    raise ValueError("该决策已失效，请重新读取 next_decision。")
                if self.lineup:
                    raise ValueError("已有推演正在运行。")
                job = self.lineup = {"id": secrets.token_hex(8), "plans": args.get("plans", [])}
                self.changed.notify_all()
                if not self.changed.wait_for(lambda: "reply" in job or self.pending is not pending or self.answer, 22):
                    raise ValueError("推演超时，未提交动作。")
                if self.pending is not pending or self.answer:
                    raise ValueError("推演期间决策已失效。")
                reply = job["reply"]
                if "error" in reply:
                    raise ValueError(reply["error"])
                return {"decisionId": pending["decisionId"], **reply["result"]}
        if name in {item["name"] for item in ANALYSIS_TOOLS}:
            return inspect_catalog(name, args.get("query"))
        if name not in {item["name"] for item in TOOLS}:
            raise ValueError("未知工具。请用 next_decision 等待启动器提供局面。")
        if name not in {item["name"] for item in DECISIONS}:
            return call(local_index(), name, args)
        with self.changed:
            if not self.pending or self.answer or args.get("decisionId") != self.pending["decisionId"]:
                raise ValueError("该决策已失效，请重新读取 next_decision。")
            action = json.loads(call(None, name, {k: v for k, v in args.items() if k != "decisionId"}))
            p = self.pending
            try:
                decode(action, p["legalActions"], p["state"]["self"], p["screen"] == "prep" and p["only"] is None,
                       bool(p.get("ctx", {}).get("makeRoom")))
            except Stop as error:
                raise ValueError(f"{error} 动作未提交，请保留当前 decisionId 改选。") from error
            self.answer = action
            self.last_contact = time.monotonic()
            self.changed.notify_all()
            return {"accepted": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Never log session URLs.

    def do_GET(self):
        self.send_error(405)

    def respond(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        bridge = self.server.bridge
        if self.headers.get("Origin") or self.path not in (bridge.path, bridge.worker_path):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8_388_608:
                return self.send_error(413)
            msg = json.loads(self.rfile.read(length))
            if not isinstance(msg, dict):
                return self.send_error(400)
        except ValueError:
            return self.send_error(400)
        if self.path != bridge.path:
            return self.respond(bridge.publish(self.path, msg))
        if "id" not in msg:
            return self.respond(None, 202)
        self.respond(rpc(msg, bridge.invoke))


def rpc(msg, invoke):
    reply = {"jsonrpc": "2.0", "id": msg["id"]}
    method, params = msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        version = params.get("protocolVersion")
        result = {
            "protocolVersion": version if version in ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05") else "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ArkHarness", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list(agent_tools())}
    elif method == "tools/call":
        try:
            value = invoke(params["name"], params.get("arguments") or {})
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            result = {"content": [{"type": "text", "text": text}]}
        except (OSError, ValueError, LookupError, TypeError, AttributeError, Stop) as exc:
            result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
    else:
        return {**reply, "error": {"code": -32601, "message": "Method not found"}}
    return {**reply, "result": result}

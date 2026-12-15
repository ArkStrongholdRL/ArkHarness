"""End-to-end localhost agent session, with no emulator or model."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from harness.core.actions import Ctx
from harness.core.errors import Stop
from harness.decision import create_decision_backend
from tools.agent_bridge import Bridge, decision_client
from tools import agent_mcp


def native_server(folder):
    session = Path(folder) / "agent-session.json"
    bridge = Bridge(session)
    entry = f"import sys; sys.path.insert(0, {str(agent_mcp.ROOT)!r}); from tools.agent_mcp import main, Path; main(Path({str(session)!r}))"
    proc = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", entry], cwd=folder,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf8",
    )
    with ThreadPoolExecutor(max_workers=3) as pool:
        def request(method, **params):
            msg = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            return json.loads(pool.submit(proc.stdout.readline).result(5))["result"]

        def tool(name, **args):
            return request("tools/call", name=name, arguments=args)

        def decision():
            return json.loads(tool("next_decision", wait=2)["content"][0]["text"])

        try:
            assert request("initialize", protocolVersion="2025-06-18")["protocolVersion"] == "2025-06-18"
            assert {"next_decision", "evaluate_lineup", "inspect_operator", "inspect_bond",
                    "inspect_enemy", "inspect_item"} <= {t["name"] for t in request("tools/list")["tools"]}
            assert tool("next_decision")["isError"]
            prompt = bridge.prompt()
            assert "codex mcp add" in prompt and "claude mcp add" in prompt and bridge.base not in prompt
            request("tools/list")
            assert not bridge.connected
            assert not tool("next_decision").get("isError") and bridge.connected
            idle = json.loads(tool("next_decision")["content"][0]["text"])
            if idle["next"] != "next_decision" or "start_match" in prompt:
                raise ValueError(idle)
            for mode in ("resume", "new"):
                if not tool("start_match", mode=mode).get("isError") or bridge.worker_path:
                    raise ValueError("MCP must not start a match")
            waiting = pool.submit(decision)
            bridge.start()
            backend = create_decision_backend(backend="mcp", mcp_handler=decision_client(bridge.base + bridge.worker_path))
            state = {"match": {"round": 2}, "self": {"shop": {"slots": []}}}
            task = pool.submit(backend.decide, state, "prep", ctx=Ctx())
            first = waiting.result(4)["decisionId"]
            assert "霰射弹头" in str(tool("inspect_operator", query="陨星"))
            assert "自然回复生命" in str(tool("inspect_enemy", query="enemy_1043_zomsbr"))
            assert "维式重锤" in str(tool("inspect_bond", query="维多利亚"))
            assert "法术伤害" in str(tool("inspect_item", query="伊比利亚骨刺刀"))
            assert tool("evaluate_lineup", decisionId="stale")["isError"]
            assert tool("evaluate_lineup", decisionId=first)["isError"]
            assert bridge.invoke("next_decision", {"after": first}) == {"status": "waiting"}
            assert "乌萨斯" in str(tool("guide_context", bonds=["乌萨斯"], round=2))
            assert tool("choose_action", decisionId=first, actionId=1234)["isError"]
            assert not tool("choose_action", decisionId=first, actionId=0).get("isError")
            assert task.result(3).command == {"name": "end"}
            task = pool.submit(backend.decide, state, "prep", ctx=Ctx())
            assert decision()["decisionId"] != first
            assert tool("choose_action", decisionId=first, actionId=0)["isError"]
            bridge.end()
            assert decision() == {"status": "ended"}
            assert isinstance(task.exception(3), Stop)
            bridge.close()
            assert not session.exists()
            bridge = Bridge(session)
            worker = bridge.start()
            waiting = pool.submit(decision_client(worker), {"round": 1})
            with bridge.changed:
                if not bridge.changed.wait_for(lambda: bridge.pending is not None, 3):
                    raise TimeoutError("No pending decision before agent connection")
            if bridge.connected or not session.exists():
                raise ValueError("Launcher-first session was not published")
            bridge.end()
            if not isinstance(waiting.exception(3), Stop):
                raise ValueError("Stop must release the worker even before an agent connects")
            bridge.prompt()
            assert not tool("next_decision").get("isError") and bridge.connected
            bridge.start()
            bridge.end("ADB 设备未上线")
            assert decision() == {"status": "ended", "error": "ADB 设备未上线"}
            proc.stdin.close()
            assert proc.wait(5) == 0
        finally:
            bridge.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def main():
    bridge = Bridge()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = bridge.base + bridge.path

    def rpc(method, **params):
        data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        with opener.open(url, data, timeout=5) as response:
            return json.load(response)["result"]

    def call(name, **args):
        result = rpc("tools/call", name=name, arguments=args)
        assert not result.get("isError"), result
        return result["content"][0]["text"]

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        assert url not in bridge.prompt()
        assert "tools" in rpc("initialize")["capabilities"]
        names = {item["name"] for item in rpc("tools/list")["tools"]}
        if "start_match" in names or not {"next_decision", "guide_context", "move", "choose_action"} <= names:
            raise ValueError(names)
        assert json.loads(call("next_decision"))["status"] == "idle"
        worker = bridge.start()
        assert worker not in bridge.prompt()
        backend = create_decision_backend(backend="mcp", mcp_handler=decision_client(worker))
        state = {"match": {"round": 2}, "self": {"shop": {"slots": []}, "hand": [{"uid": 8}],
                                                 "deployTiles": {"10,6": "melee"}}}
        task = pool.submit(backend.decide, state, "prep", ctx=Ctx())
        pending = json.loads(call("next_decision", wait=2))
        assert pending["round"] == 2
        assert "乌萨斯" in call("guide_context", bonds=["乌萨斯"], round=2)
        args = {"decisionId": pending["decisionId"], "actionId": 0}
        move = dict(decisionId=pending["decisionId"], uid=8, dir="RIGHT", to=dict(area="board", row=10, col=8))
        rejected = rpc("tools/call", name="move", arguments=move)
        if (not rejected.get("isError") or "10,6" not in rejected["content"][0]["text"]
                or json.loads(call("next_decision"))["decisionId"] != pending["decisionId"] or task.done()):
            raise ValueError(rejected)
        assert rpc("tools/call", name="choose_action", arguments={**args, "actionId": 1234})["isError"]
        assert json.loads(call("choose_action", **args))["accepted"]
        assert task.result(2).command == {"name": "end"}
        task = pool.submit(backend.decide, state, "prep", ctx=Ctx())
        assert json.loads(call("next_decision", wait=2))["decisionId"] != args["decisionId"]
        assert rpc("tools/call", name="choose_action", arguments=args)["isError"]
        bridge.end()
        assert json.loads(call("next_decision"))["status"] == "ended"
        try:
            task.result(2)
        except Stop:
            pass
        else:
            raise AssertionError("Stop must interrupt the pending decision")
    finally:
        bridge.close()
        pool.shutdown()
    print("Local agent MCP session passed")


if __name__ == "__main__":
    main()
    with TemporaryDirectory() as folder:
        native_server(folder)

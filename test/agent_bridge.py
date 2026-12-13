"""End-to-end localhost agent session, with no emulator or model."""

import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from harness.core.actions import Ctx
from harness.core.errors import Stop
from harness.decision import create_decision_backend
from tools.agent_bridge import Bridge, decision_client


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
        assert url in bridge.prompt()
        assert "tools" in rpc("initialize")["capabilities"]
        names = {item["name"] for item in rpc("tools/list")["tools"]}
        assert {"next_decision", "guide_context", "move", "choose_action"} <= names
        assert json.loads(call("next_decision"))["status"] == "waiting"
        worker = bridge.start()
        assert worker not in bridge.prompt()
        backend = create_decision_backend(backend="mcp", mcp_handler=decision_client(worker))
        state = {"match": {"round": 2}, "self": {"shop": {"slots": []}}}
        task = pool.submit(backend.decide, state, "prep", ctx=Ctx())
        pending = json.loads(call("next_decision", wait=2))
        assert pending["round"] == 2
        assert "乌萨斯" in call("guide_context", bonds=["乌萨斯"], round=2)
        args = {"decisionId": pending["decisionId"], "actionId": 0}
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

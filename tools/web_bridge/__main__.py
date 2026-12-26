"""Loopback transport between a web player and the launcher's existing MCP session."""
import argparse
import asyncio
import json
from pathlib import Path
import secrets

from aiohttp import web

from tools.agent_mcp import forward
from .actions import resolve, view

SESSION = Path(__file__).resolve().parents[2] / "config/agent-session.json"


async def call(session, name, **arguments):
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": name, "arguments": arguments}}
    response = await asyncio.to_thread(forward, msg, session)
    result = response["result"]
    text = result["content"][0]["text"]
    if result.get("isError"):
        raise ValueError(text)
    return json.loads(text)


def application(origin, token, session=SESSION):
    owner = asyncio.Lock()

    async def module(request):
        path = Path(__file__).with_name(request.match_info["module"] + ".mjs")
        return web.Response(text=path.read_text("utf8"), content_type="text/javascript",
                            headers={"Access-Control-Allow-Origin": origin, "Cache-Control": "no-store"})

    async def connect(request):
        if request.headers.get("Origin") != origin or owner.locked():
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=8192)
        async with owner:
            await ws.prepare(request)
            try:
                auth = await ws.receive(timeout=5)
                if auth.type != web.WSMsgType.TEXT or not secrets.compare_digest(auth.data.encode(), token.encode()):
                    return await close(ws)
            except asyncio.TimeoutError:
                return await close(ws)
            await ws.send_json({"type": "connected"})
            pending = None
            revision = secrets.randbits(48)
            previous = None
            async for message in ws:
                if message.type != web.WSMsgType.TEXT:
                    break
                try:
                    req = json.loads(message.data)
                    if not isinstance(req, dict):
                        raise ValueError("需要 JSON 对象")
                    if req.get("op") == "view":
                        state = await call(session, "next_decision", after=previous, wait=10)
                        if "decisionId" not in state:
                            pending = None
                            await ws.send_json(state)
                            continue
                        if not pending or state["decisionId"] != pending["decisionId"]:
                            revision += 1
                        pending = state
                        await ws.send_json(view(state, revision))
                    elif req.get("op") == "act":
                        if not pending or type(req.get("revision")) is not int or req["revision"] != revision:
                            raise ValueError("局面已过期，请重新获取")
                        name, args = resolve(pending, req.get("steps"))
                        decision = pending["decisionId"]
                        pending = None
                        result = await call(session, name, decisionId=decision, **args)
                        previous = decision
                        await ws.send_json(result)
                    else:
                        raise ValueError("仅支持 view 和 act")
                except (ValueError, RecursionError) as error:
                    await ws.send_json({"error": str(error)})
        return ws

    app = web.Application()
    app.router.add_get("/{module:client|stronghold}.mjs", module)
    app.router.add_get("/ws", connect)
    return app


async def close(ws):
    await ws.close(code=1008)
    return ws


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="Exact browser origin, e.g. http://localhost:3000")
    parser.add_argument("--port", type=int, default=18761)
    parser.add_argument("--session", type=Path, default=SESSION)
    args = parser.parse_args()
    token = secrets.token_urlsafe(32)
    print(f"ws://127.0.0.1:{args.port}/ws   临时连接码 {token}", flush=True)
    web.run_app(application(args.origin, token, args.session), host="127.0.0.1", port=args.port, access_log=None)


if __name__ == "__main__":
    main()

"""Outbound Stronghold Protocol room client, one MCP decision per revision."""
import argparse
import asyncio
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import aiohttp

from harness.adapters.mcp.backend import legal_actions
from harness.core.actions import ACT
from harness.catalog import load
from harness.core.errors import Stop
from tools.agent_mcp import forward
from .actions import frame, resolve

SESSION = Path(__file__).resolve().parents[2] / "config/agent-session.json"
SITE = "wss://ark.harco.top/ws"


async def call(session, name, **arguments):
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": name, "arguments": arguments}}
    response = await asyncio.to_thread(forward, msg, session)
    result = response["result"]
    text = result["content"][0]["text"]
    if result.get("isError"):
        # A transport failure may have occurred after submission. Never resend.
        raise RuntimeError(text)
    return json.loads(text)


async def live(session, ws):
    previous = None
    while True:
        # Keep reading control frames and pings even while MCP waits for the game.
        waiting = asyncio.create_task(call(session, "next_decision", after=previous, wait=10))
        incoming = asyncio.create_task(receive(ws, "harness.act"))
        try:
            while not waiting.done():
                done, _ = await asyncio.wait((waiting, incoming), return_when=asyncio.FIRST_COMPLETED)
                if incoming in done:
                    rev = incoming.result().get("revision")
                    if type(rev) is not int:
                        raise ValueError("缺少有效的 revision")
                    await ws.send_json(dict(t="harness.result", revision=rev, accepted=False, error="当前没有待决策局面"))
                    incoming = asyncio.create_task(receive(ws, "harness.act"))
            payload = waiting.result()
        finally:
            for task in (incoming, waiting):
                task.cancel()
            await asyncio.gather(incoming, waiting, return_exceptions=True)
        if "decisionId" in payload:
            previous = payload["decisionId"]
        yield payload
        if payload.get("status") == "ended":
            return


async def replay(path):
    """Only project decision states, never forward raw log rows or replay their commands."""
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            screen, state = row.get("screen"), row.get("state")
            if screen not in ("prep", "card", "reward", "command") or not state:
                continue
            only = None
            if screen == "prep" and (row.get("command") or {}).get("name") == "reward":
                offer = (state["self"].get("shop") or {}).get("rewardOffer")
                if not offer or not offer.get("slots"):
                    continue
                only = slice(ACT["REWARD"], ACT["PERSONAL"])
            make_room = bool(row.get("makeRoom"))
            legal = legal_actions(state, screen, only, make_room)
            if legal or make_room:
                yield dict(screen=screen, round=state["match"]["round"], state=state, legalActions=legal,
                           only=[only.start, only.stop] if only else None, ctx={"makeRoom": make_room})
    yield dict(status="ended")


async def receive(ws, expected):
    async for message in ws:
        if message.type != aiohttp.WSMsgType.TEXT:
            break
        data = message.json()
        if not isinstance(data, dict):
            raise ValueError("网页卫消息格式错误")
        if data.get("t") == expected:
            return data
        if data.get("t") in ("room.closed", "error", "harness.act"):
            raise RuntimeError(f"等待 {expected} 时网页卫拒绝请求或房间已失效")
    raise ConnectionError("网页卫已断开，未重发操作")


def announce(status, code="", key=""):
    if status == "open":
        print(f"网页卫房号 {code}，一次性配对码 {key}。请勿分享，配对后将开始同步局面。", flush=True)


async def pair(ws, notify):
    async with asyncio.timeout(15):
        await ws.send_json(dict(t="hello", rid=1, name="ArkHarness", version=1, noReplace=True))
        if (await receive(ws, "welcome")).get("version") != 1:
            raise ValueError("网页卫协议版本不兼容")
        await ws.send_json(dict(t="harness.create", rid=2, version=1))
        room = await receive(ws, "harness.created")
    code, key = room.get("code"), room.get("pairCode")
    if (room.get("version") != 1 or not isinstance(code, str) or not re.fullmatch("[A-Z0-9]{4}", code)
            or not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_-]{22,64}", key)):
        raise ValueError("网页卫未返回有效的 v1 房号和配对码")
    notify("open", code, key)
    async with asyncio.timeout(300):
        await receive(ws, "harness.paired")
    notify("paired")


async def decide(ws, payload, revision, session, gd):
    snapshot = frame(payload, revision)
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(raw.encode()) > 65536:
        raise ValueError("局面超过网页卫 64 KiB 限制")
    await ws.send_str(raw)
    while True:
        request = await receive(ws, "harness.act")
        rev = request.get("revision")
        if type(rev) is not int:
            raise ValueError("缺少有效的 revision")
        try:
            if rev != revision:
                raise ValueError("局面已过期")
            name, args = resolve(snapshot, request.get("action"), gd)
        except (ValueError, Stop) as error:
            await ws.send_json(dict(t="harness.result", revision=rev, accepted=False, error=str(error)))
            continue
        if session is not None:
            result = await call(session, name, decisionId=payload["decisionId"], **args)
            if result.get("accepted") is not True:
                raise RuntimeError("MCP 未确认接收，已停止同步")
        await ws.send_json(dict(t="harness.result", revision=revision, accepted=True))
        return


async def run(address, session=None, history=None, notify=announce):
    """Open one room and serve it until the match or the connection ends. Without a session, show the history."""
    url = urlsplit(address)
    local = url.hostname in ("127.0.0.1", "localhost", "::1")
    if (not url.hostname or url.username is not None or url.path != "/ws" or url.query or url.fragment
            or not (url.scheme == "wss" or local and url.scheme == "ws")):
        raise ValueError("请使用无凭据和参数的 wss://站点/ws，本机联调可用 ws")
    gd = load()
    if session is not None and not session.is_file():
        raise ValueError("未找到启动器会话，请先选择 MCP 并开始或接管对局")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as client:
        async with client.ws_connect(address, heartbeat=20, max_msg_size=65536) as ws:
            await pair(ws, notify)
            source = replay(history) if session is None else live(session, ws)
            revision = 0
            async for payload in source:
                if "status" in payload:
                    status = payload["status"]
                    await ws.send_json(dict(t="harness.status", status=status))
                    if status == "ended" and payload.get("error"):
                        raise RuntimeError(payload["error"])
                    continue
                revision += 1
                mode = payload["state"]["config"]["modeId"]
                async with asyncio.timeout(180 if session else None):
                    await decide(ws, payload, revision, session, gd.for_mode(mode))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=SITE)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--session", type=Path, default=SESSION, help="Launcher agent-session.json")
    source.add_argument("--replay", type=Path, help="Use historical decisions.jsonl without contacting MCP")
    args = parser.parse_args()
    print(f"连接 {args.url}，模式为{'历史回放' if args.replay else '真机控制'}。", flush=True)
    try:
        asyncio.run(run(args.url, None if args.replay else args.session, args.replay))
    except TimeoutError:
        raise SystemExit("网页卫连接、配对或决策超时") from None
    except (aiohttp.ClientError, OSError, RuntimeError, ValueError, KeyError, Stop) as error:
        raise SystemExit(f"网页卫连接结束：{error}") from None


if __name__ == "__main__":
    main()

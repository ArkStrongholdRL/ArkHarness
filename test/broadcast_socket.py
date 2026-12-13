"""Exercise OBS shutdown with a real loopback WebSocket and no emulator or chat room."""
import asyncio
import socket
from threading import Event
from unittest.mock import patch

from aiohttp import ClientSession

from harness.core.events import Events
from harness.plugins.broadcast import Broadcast
from tools.obs_hud import Hud, PrimaryPoll


async def main():
    ready = Event()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    plugin = Broadcast.__new__(Broadcast)
    with patch.object(Hud, "_poll_now_playing", return_value=None), patch(
        "tools.obs_hud.print", side_effect=lambda *args, **kwargs: ready.set()
    ):
        plugin.hud = Hud(port=port)
        events = Events()
        events.subscribe(plugin, "match_result")
        try:
            if not await asyncio.to_thread(ready.wait, 4):
                raise RuntimeError("OBS server did not start")
            async with ClientSession() as session:
                async with session.ws_connect(f"http://127.0.0.1:{port}/ws") as ws:
                    initial = await ws.receive_json(timeout=2)
                    if initial["type"] != "stats":
                        raise ValueError(initial)
                    poll = plugin.hud.primary = PrimaryPoll({"ursusShip": "乌萨斯", "yanShip": "炎"})
                    poll.start()
                    opened = await ws.receive_json(timeout=2)
                    if [o["count"] for o in opened["nextPrimary"]] != [0, 0]:
                        raise ValueError(opened)
                    async with session.post(f"http://127.0.0.1:{port}/vote",
                                            json={"text": "炎", "user": 23}) as response:
                        if not (await response.json())["ok"]:
                            raise ValueError("vote rejected")
                    update = await ws.receive_json(timeout=2)
                    if update["nextPrimary"][1] != {"name": "炎", "count": 1}:
                        raise ValueError(update)
                    async with session.ws_connect(f"http://127.0.0.1:{port}/ws") as other:
                        if (await other.receive_json(timeout=2))["nextPrimary"] != update["nextPrimary"]:
                            raise ValueError("missing current vote on reconnect")
                    poll.take()
                    if (await ws.receive_json(timeout=2))["nextPrimary"]:
                        raise ValueError("poll not closed")
                    events.emit("match_result", 7, 15, result={"outcome": "completed"})
                    await asyncio.to_thread(events.close)
                    last = await ws.receive_json(timeout=2)
                    if last.get("phase") != "game_over" or last["stats"]["session"]["wins"] != 1:
                        raise ValueError(last)
        finally:
            events.close()
            plugin.hud.close()
            await asyncio.to_thread(plugin.hud.thread.join, 3)
    print("OBS client received the final match result during shutdown")


if __name__ == "__main__":
    asyncio.run(main())

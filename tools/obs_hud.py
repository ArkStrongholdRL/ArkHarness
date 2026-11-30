"""Local OBS browser source. Run with --mock to preview without a device."""

import argparse
import asyncio
from collections import deque
from contextlib import suppress
import json
import logging
from pathlib import Path
from threading import Event, Thread
import time

import numpy as np

from harness.encode.encoder import ACT, FC

LOG = logging.getLogger(__name__)
PORT = 8765
PAGE = Path(__file__).with_suffix(".html")


def _at(rows, index):
    return (rows[index] or {}) if index < len(rows) else {}


def describe(action, state, encoder):
    own, match, gd = state["self"], state["match"], encoder.gd
    shop = own.get("shop") or {}
    if action < ACT["BUY"]:
        kind, label = (
            ("end", "结束准备"), ("refresh", "刷新商店"), ("level", "升级商店"),
            ("freeze", "解冻商店" if shop.get("frozen") else "冻结商店"),
        )[action]
        return kind, label
    if action < ACT["SELL"]:
        index = action - ACT["BUY"]
        slot = _at(shop.get("slots") or [], index)
        item = slot.get("kind") == "item"
        rec = (gd.item if item else gd.chess)(slot.get("id")) or {}
        name = rec.get("name") or f"第 {index + 1} 格"
        price = slot.get("price")
        fee = f"（{price} 费）" if price is not None else ""
        return "buy", f"{'买入道具' if item else '买入'} {name}{fee}"
    if action < ACT["REWARD"]:
        index = action - ACT["SELL"]
        piece = _at(encoder.owned(own), index)
        rec = gd.chess(piece.get("id")) or gd.item(piece.get("id")) or {}
        return "sell", f"卖出 {rec.get('name') or f'第 {index + 1} 格'}"
    if action < ACT["PERSONAL"]:
        index = action - ACT["REWARD"]
        slot = _at((shop.get("rewardOffer") or {}).get("slots") or [], index)
        rec = gd.chess(slot.get("id")) or gd.item(slot.get("id")) or {}
        return "reward", f"拿取奖励 {rec.get('name') or f'第 {index + 1} 格'}"
    if action < ACT["BAND"]:
        source = match.get("sp") if action >= ACT["CARD"] else own.get("personalChoice")
        index = action - (ACT["CARD"] if action >= ACT["CARD"] else ACT["PERSONAL"])
        card = _at((source or {}).get("cards") or [], index)
        verb = "接取悬赏" if card.get("kind") == "bounty" else "选机变卡"
        return "card", f"{verb} {card.get('name') or f'第 {index + 1} 张'}"
    rec = gd.band(_at(encoder.vocab.band_list, action - ACT["BAND"])) or {}
    return "band", f"选择指挥官 {rec.get('name') or '候选'}"


def ranked_actions(logits, mask):
    legal = np.flatnonzero(mask)
    scores = logits[legal].astype(np.float64)
    finite = np.isfinite(scores)
    legal, scores = legal[finite], scores[finite]
    if not legal.size:
        return []
    weights = np.exp(scores - scores.max())
    probabilities = weights / weights.sum()
    return [(int(legal[i]), float(probabilities[i]))
            for i in np.argsort(-probabilities, kind="stable")[:3]]


def decision_tags(top, stats, hp):
    tags = []
    if len(top) > 1 and top[0]["prob"] - top[1]["prob"] < .10:
        tags.append("CLOSE_CALL")
    if top and top[0]["prob"] >= .95 and top[0]["kind"] != "end":
        tags.append("HIGH_CONFIDENCE")
    if stats["consecutiveRefreshes"] >= 4:
        tags.append("TILT_REFRESH")
    if hp is not None and 0 < hp <= 5:
        tags.append("LOW_HP")
    return tags


class Hud:
    def __init__(self, port=PORT):
        self.pending = deque(maxlen=32)
        self.stopped = Event()
        self.sidecar = None
        self.game = self.round = self.last_phase = None
        self.total_refreshes = self.consecutive_refreshes = self.low_hp_rounds = 0
        self.round_hp_known = False
        self.thread = Thread(target=self._run, args=(port,), daemon=True, name="obs-hud")
        self.thread.start()

    def close(self):
        self.stopped.set()
        if self.sidecar is not None:
            self.sidecar.close()

    def _run(self, port):
        try:
            asyncio.run(self._serve(port))
        except ModuleNotFoundError as error:
            LOG.error("OBS HUD dependency missing (%s). Install aiohttp>=3.12,<4.", error.name)
        except OSError as error:
            LOG.error("OBS HUD could not bind to 127.0.0.1:%s: %s", port, error)
        except Exception:
            LOG.exception("OBS HUD service stopped")
        finally:
            self.close()

    def _observe(self, game, rnd, hp=None):
        if game != self.game:
            self.game, self.round = game, None
            self.total_refreshes = self.low_hp_rounds = 0
        if rnd != self.round:
            self.round = rnd
            self.consecutive_refreshes = 0
            self.round_hp_known = False
        if rnd and hp is not None and not self.round_hp_known:
            self.round_hp_known = True
            self.low_hp_rounds += int(0 < hp <= 5)

    def _stats(self):
        return {"consecutiveRefreshes": self.consecutive_refreshes,
                "totalRefreshes": self.total_refreshes, "lowHpRounds": self.low_hp_rounds}

    def confirmed(self, action):
        if action == ACT["REFRESH"]:
            self.total_refreshes += 1
            self.consecutive_refreshes += 1
        elif ACT["BUY"] <= action < ACT["SELL"]:
            self.consecutive_refreshes = 0

    def phase(self, game, rnd, phase, message):
        key = (game, rnd, phase)
        if key != self.last_phase:
            self._observe(game, rnd)
            self.last_phase = key
            self.pending.append({"type": "phase_change", "gameIndex": game, "round": rnd,
                                 "phase": phase, "message": message, "stats": self._stats()})

    def decision(self, game, state, phase, encoder, plan, obs, mask, capture, chosen):
        rnd, hp = state["match"]["round"], state["self"].get("lp")
        self._observe(game, rnd, hp)
        self.last_phase = (game, rnd, phase)
        self.pending.append((game, state, phase, encoder, plan, obs, mask, capture, chosen,
                             self._stats(), time.time_ns() // 1_000_000))

    def _bounty(self, state, phase, encoder, obs, chosen):
        own, match = state["self"], state["match"]
        if phase == "card":
            cards = (match.get("sp") or {}).get("cards") or []
            offers = [(i, c) for i, c in enumerate(cards) if c and c.get("kind") == "bounty"]
            if offers:
                i, card = next(((i, c) for i, c in offers if chosen == ACT["CARD"] + i), offers[0])
                chance = float(obs[encoder.blocks["cards"][0] + i * FC + 10])
                return {"active": True, "cardName": card.get("name") or "悬赏", "killChance": chance}
        active = own.get("bounties") or []
        if not active:
            return {"active": False}
        card = active[-1]["card"]
        enemy = encoder.gd.enemy(card.get("enemyKey")) or {}
        chance = None
        if match.get("stageId") and own.get("nextEnemies"):
            from harness.sidecar import Sidecar

            try:
                if self.sidecar is None:
                    self.sidecar = Sidecar()
                if not self.stopped.is_set():
                    chance = self.sidecar.request("killChance", state, card={**card, "kind": "bounty"})["p"]
                    self.sidecar.ms.clear()
            except (OSError, RuntimeError, ValueError):
                LOG.debug("HUD bounty estimate unavailable", exc_info=True)
        return {"active": True, "cardName": f"悬赏 · {enemy.get('name') or '目标'}", "killChance": chance}

    def _decision(self, game, state, phase, encoder, plan, obs, mask, capture, chosen, stats, ts):
        own, match = state["self"], state["match"]
        top = []
        for action, probability in ranked_actions(capture[0][0], mask) if capture else []:
            kind, label = describe(action, state, encoder)
            top.append({"actionId": action, "label": label, "kind": kind,
                        "prob": probability, "chosen": action == chosen})
        primary = None
        plan_obs = obs[encoder.dim:]
        if plan_obs[0]:
            primary = plan.bond_ids[int(plan_obs[1:1 + len(plan.bond_ids)].argmax())]
        bond = (encoder.gd.bond(primary) or {}).get("name")
        layers = next((x.get("layers") for x in own.get("bonds") or [] if x.get("bondId") == primary), None)
        hp = own.get("lp")
        return {
            "type": "decision", "ts": ts,
            "game": {"gameIndex": game, "round": match["round"], "phase": phase, "hp": hp,
                     "gold": own.get("funds"), "shopLevel": (own.get("shop") or {}).get("level"),
                     "bossRevealed": bool(match.get("bossId"))},
            "plan": {"primaryBond": primary, "primaryBondName": bond, "layers": layers},
            "bounty": self._bounty(state, phase, encoder, obs, chosen),
            "topK": top, "selectedLabel": describe(chosen, state, encoder)[1], "stats": stats,
            "tags": decision_tags(top, stats, hp),
        }

    async def _serve(self, port):
        from aiohttp import web

        clients = {}
        latest = None
        waiting = None

        async def page(request):
            return web.FileResponse(PAGE)

        async def websocket(request):
            # Only the local HUD page needs browser access to this endpoint.
            origin = request.headers.get("Origin")
            if origin and origin != f"http://127.0.0.1:{port}":
                raise web.HTTPForbidden()
            ws = web.WebSocketResponse(heartbeat=15)
            await ws.prepare(request)
            queue = asyncio.Queue(maxsize=1)
            clients[ws] = queue
            if latest is not None:
                queue.put_nowait(latest)

            async def send():
                try:
                    while True:
                        await asyncio.wait_for(ws.send_str(await queue.get()), timeout=2)
                except (TimeoutError, ConnectionError):
                    await ws.close()

            sender = asyncio.create_task(send())
            try:
                async for _ in ws:
                    pass
            finally:
                clients.pop(ws, None)
                sender.cancel()
                with suppress(asyncio.CancelledError):
                    await sender
            return ws

        app = web.Application()
        app.router.add_get("/obs_hud.html", page)
        app.router.add_get("/ws", websocket)
        runner = web.AppRunner(app, shutdown_timeout=1)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", port).start()
            while not self.stopped.is_set():
                while not clients and self.pending:
                    waiting = self.pending.popleft()
                    latest = None
                if not clients or (waiting is None and not self.pending):
                    await asyncio.sleep(.025)
                    continue
                if waiting is not None:
                    item, waiting = waiting, None
                else:
                    item = self.pending.popleft()
                try:
                    event = item if isinstance(item, dict) else await asyncio.to_thread(self._decision, *item)
                    latest = json.dumps(event, ensure_ascii=False, allow_nan=False)
                except Exception:
                    LOG.exception("Could not build OBS HUD event")
                    continue
                for queue in clients.values():
                    if queue.full():
                        queue.get_nowait()
                    queue.put_nowait(latest)
        finally:
            await asyncio.gather(*(ws.close() for ws in list(clients)), return_exceptions=True)
            await runner.cleanup()


def mock(hud):
    for step in range(1, 10**9):
        game, rnd = 1 + (step - 1) // 32, 1 + ((step - 1) // 8) % 4
        hp = 4 if rnd >= 3 else 12
        if step % 32 == 1:
            hud.phase(game, 1, "new_game", "新对局")
        elif step % 8 in (0, 7):
            phase, label = ("battle", "开战") if step % 8 == 7 else ("settlement", "结算")
            hud.phase(game, rnd, phase, f"第 {rnd} 回合{label}")
        else:
            hud._observe(game, rnd, hp)
            close = step % 8 == 1
            prob = ([.51, .45, .03] if close else [.96, .02, .01] if step % 8 == 6 else [.73, .19, .05])
            refresh = step % 8 in (2, 3, 4, 5)
            labels = [(1, "刷新商店", "refresh"), (4, "买入 银灰（4 费）", "buy"), (0, "结束准备", "end")]
            if not refresh:
                labels[0], labels[1] = labels[1], labels[0]
            top = [{"actionId": action, "label": label, "kind": kind, "prob": p, "chosen": i == 0}
                   for i, ((action, label, kind), p) in enumerate(zip(labels, prob))]
            hud.confirmed(top[0]["actionId"])
            stats = hud._stats()
            hud.pending.append({
                "type": "decision", "ts": time.time_ns() // 1_000_000,
                "game": {"gameIndex": game, "round": rnd, "phase": "prep", "hp": hp,
                         "gold": 20 - step % 8 * 2, "shopLevel": rnd + 1, "bossRevealed": False},
                "plan": {"primaryBond": "ursusShip", "primaryBondName": "乌萨斯", "layers": rnd * 2},
                "bounty": {"active": rnd >= 2, "cardName": "悬赏 · 目标", "killChance": .82},
                "topK": top, "selectedLabel": top[0]["label"], "stats": stats,
                "tags": decision_tags(top, stats, hp),
            })
        if hud.stopped.wait(1):
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mock", action="store_true", required=True, help="stream simulated decisions")
    parser.parse_args()
    hud = Hud()
    status = 1
    try:
        mock(hud)
    except KeyboardInterrupt:
        status = 0
    finally:
        hud.close()
        hud.thread.join(timeout=3)
    return status


if __name__ == "__main__":
    raise SystemExit(main())

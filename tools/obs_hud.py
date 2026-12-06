"""Local OBS browser source. Run with --mock to preview without a device."""

import argparse
import asyncio
from collections import deque
from contextlib import suppress
import json
import logging
import math
from pathlib import Path
import random
import re
import struct
from threading import Event, Lock, Thread
import time
import zlib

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


_VOTE_RE = re.compile(r"^\s*#?\s*([1-3])\s*$")


def parse_vote_choice(text):
    if isinstance(text, int) and 1 <= text <= 3:
        return text - 1
    if isinstance(text, str):
        m = _VOTE_RE.match(text)
        if m:
            return int(m.group(1)) - 1
    return None


class VoteSession:
    def __init__(self, vote_id, rnd, options, ai_index, ai_prob, seconds=8.0, control=False):
        self.vote_id = vote_id
        self.round = rnd
        self.options = options
        self.ai_index = ai_index
        self.ai_prob = ai_prob
        self.seconds = seconds
        self.control = control
        self.deadline = time.monotonic() + seconds
        self.counts = [0] * len(options)
        self.voters = {}
        self.finished = False

    def cast(self, idx, user=None):
        if self.finished or not (0 <= idx < len(self.options)):
            return False
        if user:
            prev = self.voters.get(user)
            if prev == idx:
                return False
            if prev is not None:
                self.counts[prev] = max(0, self.counts[prev] - 1)
            self.voters[user] = idx
        self.counts[idx] += 1
        return True

    def start_event(self):
        return {
            "type": "vote_start",
            "voteId": self.vote_id,
            "round": self.round,
            "seconds": self.seconds,
            "control": self.control,
            "options": self.options,
            "counts": list(self.counts),
        }

    def update_event(self):
        return {
            "type": "vote_update",
            "voteId": self.vote_id,
            "counts": list(self.counts),
            "remaining": max(0.0, round(self.deadline - time.monotonic(), 1)),
        }

    def result_event(self):
        self.finished = True
        total = sum(self.counts)
        danmaku_idx = int(max(range(len(self.counts)), key=lambda i: self.counts[i])) if total > 0 else None
        agreed = (danmaku_idx == self.ai_index) if danmaku_idx is not None else None
        return {
            "type": "vote_result",
            "voteId": self.vote_id,
            "round": self.round,
            "options": self.options,
            "counts": list(self.counts),
            "totalVotes": total,
            "danmakuIndex": danmaku_idx,
            "aiIndex": self.ai_index,
            "aiProb": self.ai_prob,
            "agreed": agreed,
            "takeover": self.control and total > 0,
        }


class Hud:
    def __init__(self, port=PORT, room_id=None, danmaku_control=False, danmaku_wait_seconds=8):
        self.pending = deque(maxlen=32)
        self.stopped = Event()
        self.sidecar = None
        self.room_id = room_id
        self.danmaku_control = bool(danmaku_control)
        self.danmaku_wait_seconds = float(danmaku_wait_seconds)
        self._vote_lock = Lock()
        self._vote_seq = 0
        self.vote = None
        self.game = self.round = self.last_phase = None
        self.total_refreshes = self.consecutive_refreshes = self.low_hp_rounds = 0
        self.round_hp_known = False
        self.hp_history = []
        self.value_history = []
        self.wins = self.losses = self.win_streak = self.best_streak = 0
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
            self.hp_history = []
            self.value_history = []
        if rnd != self.round:
            self.round = rnd
            self.consecutive_refreshes = 0
            self.round_hp_known = False
        if rnd and hp is not None:
            if not self.round_hp_known:
                self.round_hp_known = True
                self.low_hp_rounds += int(0 < hp <= 5)
            if not self.hp_history or self.hp_history[-1]["round"] != rnd:
                self.hp_history.append({"round": rnd, "hp": int(hp)})
            else:
                self.hp_history[-1]["hp"] = int(hp)

    def _record_value(self, rnd, win_prob):
        if rnd and win_prob is not None:
            if not self.value_history or self.value_history[-1]["round"] != rnd:
                self.value_history.append({"round": rnd, "winProb": round(win_prob, 3)})
            else:
                self.value_history[-1]["winProb"] = round(win_prob, 3)

    def _stats(self):
        return {
            "consecutiveRefreshes": self.consecutive_refreshes,
            "totalRefreshes": self.total_refreshes,
            "lowHpRounds": self.low_hp_rounds,
            "hpHistory": list(self.hp_history),
            "valueHistory": list(self.value_history),
            "session": {
                "wins": self.wins,
                "losses": self.losses,
                "streak": self.win_streak,
                "bestStreak": self.best_streak,
            },
        }

    def record_result(self, won):
        if won:
            self.wins += 1
            self.win_streak += 1
            self.best_streak = max(self.best_streak, self.win_streak)
        else:
            self.losses += 1
            self.win_streak = 0
        self.pending.append({
            "type": "phase_change",
            "gameIndex": self.game,
            "round": self.round,
            "phase": "game_over",
            "won": bool(won),
            "message": "本局通关！" if won else "本局遗憾止步",
            "stats": self._stats(),
        })

    def start_vote(self, rnd, options, ai_index, ai_prob, seconds=8.0, control=False):
        if len(options) < 2:
            return None
        with self._vote_lock:
            self._vote_seq += 1
            self.vote = VoteSession(self._vote_seq, rnd, options, ai_index, ai_prob,
                                    seconds=seconds, control=control)
            self.pending.append(self.vote.start_event())
            return self.vote

    def await_card_vote(self, rnd, state, mask, capture, ai_action):
        own, match = state["self"], state["match"]
        source = match.get("sp") if ai_action >= ACT["CARD"] else own.get("personalChoice")
        cards = [c for c in ((source or {}).get("cards") or [])[:3] if c]
        if len(cards) < 2:
            return ai_action
        base = ACT["CARD"] if ai_action >= ACT["CARD"] else ACT["PERSONAL"]
        ai_idx = max(0, min(len(cards) - 1, ai_action - base))
        ai_prob = None
        if capture:
            for act_id, prob in ranked_actions(capture[0][0], mask):
                if act_id == ai_action:
                    ai_prob = prob
                    break
        opts = [{"label": c.get("name") or f"选项 {i + 1}",
                 "kind": "bounty" if c.get("kind") == "bounty" else "card"}
                for i, c in enumerate(cards)]
        session = self.start_vote(rnd, opts, ai_idx, ai_prob,
                                  seconds=self.danmaku_wait_seconds, control=True)
        if session is None:
            return ai_action
        deadline = session.deadline
        while not self.stopped.is_set() and time.monotonic() < deadline:
            if session.finished:
                break
            self.stopped.wait(0.1)
        self.finish_vote_if_due(force=True)
        total = sum(session.counts)
        if total <= 0:
            return ai_action
        dm_idx = int(max(range(len(session.counts)), key=lambda i: session.counts[i]))
        candidate = base + dm_idx
        if 0 <= candidate < len(mask) and mask[candidate]:
            return int(candidate)
        return ai_action

    def cast_vote(self, choice, user=None):
        idx = parse_vote_choice(choice)
        if idx is None:
            return False
        with self._vote_lock:
            if not self.vote or self.vote.finished:
                return False
            changed = self.vote.cast(idx, user=user)
            if changed:
                self.pending.append(self.vote.update_event())
            return changed

    def finish_vote_if_due(self, force=False):
        with self._vote_lock:
            if not self.vote or self.vote.finished:
                return
            if force or time.monotonic() >= self.vote.deadline:
                self.pending.append(self.vote.result_event())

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

    @staticmethod
    def _extract_win_prob(capture):
        if not capture or len(capture) < 2:
            return None
        val = float(np.asarray(capture[1]).reshape(-1)[0])
        if not math.isfinite(val):
            return None
        clamped = max(-10.0, min(10.0, val))
        return 1.0 / (1.0 + math.exp(-clamped))

    def decision(self, game, state, phase, encoder, plan, obs, mask, capture, chosen):
        rnd, hp = state["match"]["round"], state["self"].get("lp")
        self._observe(game, rnd, hp)
        win_prob = self._extract_win_prob(capture)
        self._record_value(rnd, win_prob)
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
        if phase == "card" and not self.danmaku_control:
            source = match.get("sp") if chosen >= ACT["CARD"] else own.get("personalChoice")
            cards = [c for c in ((source or {}).get("cards") or [])[:3] if c]
            if len(cards) >= 2:
                base = ACT["CARD"] if chosen >= ACT["CARD"] else ACT["PERSONAL"]
                ai_idx = max(0, min(len(cards) - 1, chosen - base))
                ai_prob = next((t["prob"] for t in top if t["actionId"] == chosen), None)
                opts = [{"label": c.get("name") or f"选项 {i + 1}",
                         "kind": "bounty" if c.get("kind") == "bounty" else "card"}
                        for i, c in enumerate(cards)]
                self.start_vote(match["round"], opts, ai_idx, ai_prob, seconds=8.0)
        win_prob = (stats.get("valueHistory") or [{}])[-1].get("winProb")
        return {
            "type": "decision", "ts": ts,
            "game": {"gameIndex": game, "round": match["round"], "phase": phase, "hp": hp,
                     "gold": own.get("funds"), "shopLevel": (own.get("shop") or {}).get("level"),
                     "bossRevealed": bool(match.get("bossId")), "winProb": win_prob},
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

        async def post_vote(request):
            try:
                body = await request.json()
            except Exception:
                return web.json_response({"ok": False, "error": "invalid json"}, status=400)
            choice = body.get("choice", body.get("text"))
            user = body.get("user")
            accepted = self.cast_vote(choice, user=user)
            return web.json_response({"ok": accepted})

        async def bilibili_danmaku(session, room_id):
            def pack(body, op):
                payload = body.encode("utf-8") if isinstance(body, str) else body
                return struct.pack(">IHHII", 16 + len(payload), 16, 1, op, 1) + payload

            def unpack_packets(data):
                pos = 0
                while pos + 16 <= len(data):
                    plen, hlen, ver, op, _ = struct.unpack(">IHHII", data[pos:pos + 16])
                    if plen < 16 or pos + plen > len(data):
                        break
                    body = data[pos + hlen:pos + plen]
                    pos += plen
                    if op == 5:
                        if ver == 2:
                            yield from unpack_packets(zlib.decompress(body))
                        elif ver == 0:
                            with suppress(Exception):
                                yield json.loads(body.decode("utf-8"))

            while not self.stopped.is_set():
                try:
                    async with session.ws_connect("wss://broadcastlv.chat.bilibili.com:2245/sub",
                                                  heartbeat=30) as bws:
                        join = json.dumps({"uid": 0, "roomid": int(room_id), "protover": 2,
                                           "platform": "web", "type": 2})
                        await bws.send_bytes(pack(join, 7))

                        async def heartbeat():
                            while not self.stopped.is_set():
                                await asyncio.sleep(30)
                                await bws.send_bytes(pack(b"", 2))

                        hb = asyncio.create_task(heartbeat())
                        try:
                            async for msg in bws:
                                if msg.type != web.WSMsgType.BINARY:
                                    continue
                                for pkt in unpack_packets(msg.data):
                                    if pkt.get("cmd") == "DANMU_MSG":
                                        info = pkt.get("info") or []
                                        text = info[1] if len(info) > 1 else ""
                                        user = info[2][1] if len(info) > 2 and isinstance(info[2], list) else None
                                        self.cast_vote(text, user=user)
                        finally:
                            hb.cancel()
                            with suppress(asyncio.CancelledError):
                                await hb
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOG.debug("Bilibili danmaku listener reconnecting", exc_info=True)
                    await asyncio.sleep(3)

        app = web.Application()
        app.router.add_get("/obs_hud.html", page)
        app.router.add_get("/ws", websocket)
        app.router.add_post("/vote", post_vote)
        runner = web.AppRunner(app, shutdown_timeout=1)
        await runner.setup()
        danmaku_session = danmaku_task = None
        if self.room_id:
            import aiohttp
            danmaku_session = aiohttp.ClientSession()
            danmaku_task = asyncio.create_task(bilibili_danmaku(danmaku_session, self.room_id))
        try:
            await web.TCPSite(runner, "127.0.0.1", port).start()
            while not self.stopped.is_set():
                self.finish_vote_if_due()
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
            if danmaku_task:
                danmaku_task.cancel()
                with suppress(asyncio.CancelledError):
                    await danmaku_task
            if danmaku_session:
                await danmaku_session.close()
            await asyncio.gather(*(ws.close() for ws in list(clients)), return_exceptions=True)
            await runner.cleanup()


def mock(hud):
    for step in range(1, 10**9):
        game, rnd = 1 + (step - 1) // 32, 1 + ((step - 1) // 8) % 4
        hp = 4 if rnd >= 3 else 12
        if step % 32 == 1:
            hud.phase(game, 1, "new_game", "新对局")
        elif step % 32 == 0:
            hud.record_result(won=(game % 3 != 0))
        elif step % 8 in (0, 7):
            phase, label = ("battle", "开战") if step % 8 == 7 else ("settlement", "结算")
            hud.phase(game, rnd, phase, f"第 {rnd} 回合{label}")
        else:
            hud._observe(game, rnd, hp)
            win_prob = (.62, .48, .21, .74)[(rnd - 1) % 4]
            hud._record_value(rnd, win_prob)
            if rnd == 2 and step % 8 == 1:
                opts = [
                    {"label": "接取悬赏 · 高价值目标", "kind": "bounty"},
                    {"label": "机变卡 · 资金周转", "kind": "card"},
                    {"label": "机变卡 · 战备补给", "kind": "card"},
                ]
                hud.start_vote(rnd, opts, ai_index=0, ai_prob=.78, seconds=5.0,
                               control=hud.danmaku_control)
            if hud.vote and not hud.vote.finished:
                for idx in random.choices([0, 1, 2], weights=[3, 5, 2], k=3):
                    hud.cast_vote(idx + 1)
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
                         "gold": 20 - step % 8 * 2, "shopLevel": rnd + 1, "bossRevealed": False,
                         "winProb": win_prob},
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
    parser.add_argument("--room", type=int, default=None, help="Bilibili live room id for danmaku voting")
    parser.add_argument("--danmaku-control", action="store_true", help="preview danmaku takeover mode")
    args = parser.parse_args()
    hud = Hud(room_id=args.room, danmaku_control=args.danmaku_control)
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

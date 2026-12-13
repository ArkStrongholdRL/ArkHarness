"""Local OBS browser source. Run with --mock to preview without a device."""

import argparse
import asyncio
from collections import deque
from contextlib import suppress
import base64
from datetime import date
import json
import logging
from pathlib import Path
import random
import re
import struct
import subprocess
from threading import Event, Lock, Thread
import time
import zlib


from harness.core.actions import ACT, owned

LOG = logging.getLogger(__name__)
PORT = 8765
PAGE = Path(__file__).with_suffix(".html")


def logged_match_results(log_dir: Path, day: date) -> list[tuple[int, bool]]:
    """Read this day's settled games in order, counting each game once."""
    results = []
    for path in log_dir.glob("game*/decisions.jsonl"):
        suffix = path.parent.name[4:]
        if not suffix.isdecimal():
            continue
        try:
            if date.fromtimestamp(path.stat().st_mtime) < day:
                continue
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if '"match end"' not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    timestamp = row.get("t")
                    outcome = row.get("result")
                    result = outcome.get("outcome") if isinstance(outcome, dict) else None
                    if (row.get("decision") == "match end" and result in {"completed", "interrupted"}
                            and isinstance(timestamp, (int, float)) and date.fromtimestamp(timestamp) == day):
                        results.append((timestamp, int(suffix), result == "completed"))
                        break
        except OSError:
            LOG.debug("Could not read HUD match history from %s", path, exc_info=True)
    return [(game, won) for _, game, won in sorted(results)]


def _at(rows, index):
    return (rows[index] or {}) if index < len(rows) else {}


def describe(action, state, gd):
    if action in (200, 201, 202, 203, 204):
        return ("move", "equip", "destroy", "command", "commandChoice")[action - 200], (
            "调整站位", "使用装备", "销毁道具", "使用指令", "选择指令")[action - 200]
    own, match = state["self"], state["match"]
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
        piece = _at(owned(own), index)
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
    return "other", "模型动作"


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


class PrimaryPoll:
    """One ballot per viewer, independent of timed card votes."""

    def __init__(self, labels):
        self.labels = labels
        self.by_name = {label: key for key, label in labels.items()}
        self.lock = Lock()
        self.dirty = Event()
        self.active = False
        self.voters = {}
        self.counts = dict.fromkeys(labels, 0)

    def start(self):
        with self.lock:
            self.active = True
            self.dirty.set()

    def cast(self, text, user):
        if not isinstance(text, str) or not isinstance(user, (str, int)) or not user:
            return False
        key = self.by_name.get(text.strip())
        if not key:
            return False
        with self.lock:
            previous = self.voters.get(user)
            if not self.active or previous == key:
                return False
            if previous:
                self.counts[previous] -= 1
            self.voters[user] = key
            self.counts[key] += 1
            self.dirty.set()
            return True

    def snapshot(self):
        with self.lock:
            return [{"name": label, "count": self.counts[key]} for key, label in self.labels.items()] if self.active else []

    def take(self):
        with self.lock:
            if not self.active:
                return None
            self.active = False
            result = {"counts": self.counts} if self.voters else None
            self.voters.clear()
            self.counts = dict.fromkeys(self.labels, 0)
            self.dirty.set()
            return result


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
    def __init__(self, port=PORT, room_id=None, danmaku_control=False, danmaku_wait_seconds=8, *, log_dir=None):
        self.pending = deque(maxlen=32)
        self.stopped = Event()
        self.sidecar = None
        self.room_id = room_id
        self.danmaku_control = bool(danmaku_control)
        self.danmaku_wait_seconds = float(danmaku_wait_seconds)
        self._vote_lock = Lock()
        self._vote_seq = 0
        self.vote = None
        self.primary = None
        self.game = self.round = self.last_phase = None
        self.total_refreshes = self.consecutive_refreshes = self.low_hp_rounds = 0
        self.round_hp_known = False
        self.hp_history = []
        self.prediction = None
        self.value_history = []
        self.wins = self.losses = self.win_streak = self.best_streak = 0
        self._result_day = date.today()
        self._recorded_games = set()
        if log_dir is not None:
            for game, won in logged_match_results(log_dir, self._result_day):
                self._recorded_games.add(game)
                self._count_result(won)
        self._now_playing_lock = Lock()
        self._now_playing = {"title": "", "artist": "", "status": "Idle"}
        self.thread = Thread(target=self._run, args=(port,), daemon=True, name="obs-hud")
        self.thread.start()
        Thread(target=self._poll_now_playing, daemon=True, name="obs-hud-media").start()

    def flush(self, timeout=1.0):
        """Drain final browser updates at shutdown, with a deadline for disconnected clients."""
        if self.thread.is_alive() and not self.stopped.is_set():
            done = Event()
            self.pending.append(done)
            done.wait(timeout)

    def close(self):
        self.stopped.set()
        if self.sidecar is not None:
            self.sidecar.close()

    def _poll_now_playing(self):
        ps = (
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
            "$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]\n"
            "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod })[0]\n"
            "$mgr = $asTask.MakeGenericMethod([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]).Invoke($null, @([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync())).GetAwaiter().GetResult()\n"
            "$out = foreach ($s in @($mgr.GetSessions())) {\n"
            "  $p = $asTask.MakeGenericMethod([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]).Invoke($null, @($s.TryGetMediaPropertiesAsync())).GetAwaiter().GetResult()\n"
            "  $pb = $s.GetPlaybackInfo()\n"
            "  @{app=[string]$s.SourceAppUserModelId; status=[string]$pb.PlaybackStatus; title=[string]$p.Title; artist=[string]$p.Artist}\n"
            "}\n"
            "$json = @($out) | ConvertTo-Json -Compress\n"
            "[Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json))"
        )
        encoded = base64.b64encode(ps.encode("utf-16le")).decode("ascii")
        while not self.stopped.is_set():
            track = {"title": "", "artist": "", "status": "Idle"}
            try:
                raw_b64 = subprocess.check_output(
                    ["powershell.exe", "-NoProfile", "-EncodedCommand", encoded],
                    text=True, encoding="ascii", errors="ignore", timeout=4,
                    stderr=subprocess.DEVNULL,
                ).strip()
                if raw_b64:
                    data = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
                    items = data if isinstance(data, list) else [data]
                    apple = [x for x in items if isinstance(x, dict) and "apple" in (x.get("app") or "").lower()]
                    pool = apple or [x for x in items if isinstance(x, dict) and x.get("title")]
                    playing = [x for x in pool if x.get("status") == "Playing"]
                    pick = (playing or pool or [None])[0]
                    if pick and pick.get("title"):
                        track = {
                            "title": pick.get("title") or "",
                            "artist": pick.get("artist") or "",
                            "status": pick.get("status") or "Playing",
                        }
            except Exception:
                pass
            with self._now_playing_lock:
                self._now_playing = track
            self.stopped.wait(3.0)

    def _run(self, port):
        try:
            asyncio.run(self._serve(port))
        except ModuleNotFoundError as error:
            print(f"OBS HUD dependency missing ({error.name}). Install aiohttp>=3.12,<4.", flush=True)
            LOG.error("OBS HUD dependency missing (%s). Install aiohttp>=3.12,<4.", error.name)
        except OSError as error:
            print(f"OBS HUD could not bind to 127.0.0.1:{port}: {error}", flush=True)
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
            self.prediction = None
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
        self._rollover_match_stats()
        return {
            "consecutiveRefreshes": self.consecutive_refreshes,
            "totalRefreshes": self.total_refreshes,
            "lowHpRounds": self.low_hp_rounds,
            "hpHistory": list(self.hp_history),
            "forecast": self.prediction,
            "valueHistory": list(self.value_history),
            "session": {
                "wins": self.wins,
                "losses": self.losses,
                "streak": self.win_streak,
                "bestStreak": self.best_streak,
            },
        }

    def _rollover_match_stats(self):
        today = date.today()
        if today != self._result_day:
            self._result_day = today
            self._recorded_games.clear()
            self.wins = self.losses = self.win_streak = self.best_streak = 0

    def _count_result(self, won):
        if won:
            self.wins += 1
            self.win_streak += 1
            self.best_streak = max(self.best_streak, self.win_streak)
        else:
            self.losses += 1
            self.win_streak = 0

    def record_result(self, won, *, game=None):
        self._rollover_match_stats()
        if game in self._recorded_games:
            return
        if game is not None:
            self._recorded_games.add(game)
        self._count_result(won)
        self.pending.append({
            "type": "phase_change",
            "gameIndex": self.game if game is None else game,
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

    def await_card_vote(self, rnd, state, actions, probabilities, ai_action):
        own, match = state["self"], state["match"]
        source = match.get("sp") if ai_action >= ACT["CARD"] else own.get("personalChoice")
        base = ACT["CARD"] if ai_action >= ACT["CARD"] else ACT["PERSONAL"]
        options = [(base + i, card) for i, card in enumerate(((source or {}).get("cards") or [])[:3])
                   if card and base + i in actions]
        if len(options) < 2 or ai_action not in dict(options):
            return ai_action
        ai_idx = next(i for i, (action, _) in enumerate(options) if action == ai_action)
        cards = [card for _, card in options]
        ai_prob = probabilities.get(ai_action)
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
        candidate = options[dm_idx][0]
        if candidate in actions:
            return int(candidate)
        return ai_action

    def cast_vote(self, choice, user=None):
        if self.primary and self.primary.cast(choice, user):
            return True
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

    def forecast(self, game, rnd, hp, loss):
        self._observe(game, rnd, hp)
        self.prediction = {"round": rnd, "hp": hp, "loss": round(loss, 1)}
        self.pending.append({"type": "forecast", "stats": self._stats()})

    def phase(self, game, rnd, phase, message):
        key = (game, rnd, phase)
        if key != self.last_phase:
            self._observe(game, rnd)
            self.last_phase = key
            self.pending.append({"type": "phase_change", "gameIndex": game, "round": rnd,
                                 "phase": phase, "message": message, "stats": self._stats()})

    def decision(self, game, state, phase, gd, metrics, chosen):
        rnd, hp = state["match"]["round"], state["self"].get("lp")
        self._observe(game, rnd, hp)
        win_prob = metrics.get("winProbability")
        self._record_value(rnd, win_prob)
        self.last_phase = (game, rnd, phase)
        self.pending.append((game, state, phase, gd, metrics, chosen,
                             self._stats(), time.time_ns() // 1_000_000))

    def _bounty(self, state, phase, gd, metrics, chosen):
        own, match = state["self"], state["match"]
        if phase == "card":
            cards = (match.get("sp") or {}).get("cards") or []
            offers = [(i, c) for i, c in enumerate(cards) if c and c.get("kind") == "bounty"]
            if offers:
                i, card = next(((i, c) for i, c in offers if chosen == ACT["CARD"] + i), offers[0])
                chances = metrics.get("bountyChances", ())
                chance = chances[i] if i < len(chances) else None
                return {"active": True, "cardName": card.get("name") or "悬赏", "killChance": chance}
        active = own.get("bounties") or []
        if not active:
            return {"active": False}
        card = active[-1]["card"]
        enemy = gd.enemy(card.get("enemyKey")) or {}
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

    def _decision(self, game, state, phase, gd, metrics, chosen, stats, ts):
        own, match = state["self"], state["match"]
        probs = metrics.get("actionProbabilities", ())
        probability = metrics.get("selectedProbability")
        top = []
        if not probs and probability is not None:
            probs = [(chosen, probability)]
        for action, probability in probs[:3]:
            kind, label = describe(action, state, gd)
            top.append({"actionId": action, "label": label, "kind": kind,
                        "prob": probability, "chosen": action == chosen})
        shop_probs = {"slots": {}, "chosen": None}
        if phase == "prep":
            for action, probability in probs:
                if action == ACT["END"]:
                    shop_probs["end"] = probability
                elif action == ACT["REFRESH"]:
                    shop_probs["refresh"] = probability
                elif action == ACT["LEVEL"]:
                    shop_probs["level"] = probability
                elif action == ACT["FREEZE"]:
                    shop_probs["freeze"] = probability
                elif ACT["BUY"] <= action < ACT["SELL"]:
                    shop_probs["slots"][str(action - ACT["BUY"])] = probability
            if ACT["BUY"] <= chosen < ACT["SELL"]:
                shop_probs["chosen"] = f"slot:{chosen - ACT['BUY']}"
            elif chosen in (ACT["END"], ACT["REFRESH"], ACT["LEVEL"], ACT["FREEZE"]):
                shop_probs["chosen"] = ("end", "refresh", "level", "freeze")[chosen]
        enemies = own.get("nextEnemies") or []
        threats = {
            "fly": sum(int(e.get("count") or 0) for e in enemies if e.get("fly")),
            "elite": sum(int(e.get("count") or 0) for e in enemies if e.get("elite")),
            "boss": sum(int(e.get("count") or 0) for e in enemies if e.get("boss")),
            "total": sum(int(e.get("count") or 0) for e in enemies),
        }
        primary = metrics.get("primaryBond")
        bond = (gd.bond(primary) or {}).get("name")
        primary_layers = None
        hp = own.get("lp")
        if phase == "card" and not self.danmaku_control:
            source = match.get("sp") if chosen >= ACT["CARD"] else own.get("personalChoice")
            base = ACT["CARD"] if chosen >= ACT["CARD"] else ACT["PERSONAL"]
            options = [(base + i, card) for i, card in enumerate(((source or {}).get("cards") or [])[:3]) if card]
            if len(options) >= 2 and chosen in dict(options):
                ai_idx = next(i for i, (action, _) in enumerate(options) if action == chosen)
                cards = [card for _, card in options]
                ai_prob = next((t["prob"] for t in top if t["actionId"] == chosen), None)
                opts = [{"label": c.get("name") or f"选项 {i + 1}",
                         "kind": "bounty" if c.get("kind") == "bounty" else "card"}
                        for i, c in enumerate(cards)]
                self.start_vote(match["round"], opts, ai_idx, ai_prob, seconds=8.0)
        win_prob = (stats.get("valueHistory") or [{}])[-1].get("winProb")
        board = [
            {
                "row": piece.get("row"),
                "col": piece.get("col"),
                "name": (gd.chess(piece.get("id")) or {}).get("name") or "",
                "golden": bool(gd.is_golden(piece.get("id"))),
                "tier": gd.tier_of(piece.get("id")),
            }
            for piece in (own.get("board") or [])
            if piece and piece.get("row") is not None and piece.get("col") is not None
        ]
        bonds = []
        for entry in (own.get("bonds") or []):
            bid = entry.get("bondId")
            if not bid:
                continue
            if bid == primary:
                primary_layers = entry.get("layers")
            count = int(entry.get("count") or 0)
            tier = int(entry.get("tier") or 0)
            layers = int(entry.get("layers") or 0)
            if count <= 0 and tier <= 0 and layers <= 0:
                continue
            rec = gd.bond(bid) or {}
            bonds.append({
                "id": bid,
                "name": rec.get("name") or bid,
                "count": count,
                "tier": tier,
                "layers": layers,
                "primary": bid == primary,
            })
        bonds.sort(key=lambda b: (not b["primary"], -b["tier"], -b["layers"], -b["count"]))
        return {
            "type": "decision", "ts": ts,
            "game": {"gameIndex": game, "round": match["round"], "phase": phase, "hp": hp,
                     "gold": own.get("funds"), "shopLevel": (own.get("shop") or {}).get("level"),
                     "bossRevealed": bool(match.get("bossId")), "winProb": win_prob},
            "plan": {"primaryBond": primary, "primaryBondName": bond, "layers": primary_layers},
            "bounty": self._bounty(state, phase, gd, metrics, chosen),
            "board": board,
            "bonds": bonds[:6],
            "shopProbs": shop_probs,
            "threats": threats,
            "topK": top, "selectedLabel": describe(chosen, state, gd)[1], "stats": stats,
            "tags": decision_tags(top, stats, hp),
        }

    async def _serve(self, port):
        from aiohttp import web

        loop = asyncio.get_running_loop()
        default_handler = loop.get_exception_handler()

        def ignore_win_reset(current_loop, context):
            exc = context.get("exception")
            if isinstance(exc, ConnectionResetError):
                return
            if default_handler is not None:
                default_handler(current_loop, context)
            else:
                current_loop.default_exception_handler(context)

        loop.set_exception_handler(ignore_win_reset)

        clients = {}
        latest = json.dumps({"type": "stats", "stats": self._stats()}, ensure_ascii=False)
        waiting = None

        async def page(request):
            return web.FileResponse(PAGE)

        async def websocket(request):
            # Allow local HUD pages served via 127.0.0.1 or localhost.
            origin = request.headers.get("Origin")
            allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            if origin and origin != "null" and origin not in allowed_origins:
                raise web.HTTPForbidden()
            ws = web.WebSocketResponse(heartbeat=15)
            await ws.prepare(request)
            queue = asyncio.Queue(maxsize=1)
            clients[ws] = queue
            if self.primary:
                initial = json.loads(latest) if latest else {"type": "primary_poll"}
                initial["nextPrimary"] = self.primary.snapshot()
                queue.put_nowait(json.dumps(initial, ensure_ascii=False))
            elif latest is not None:
                queue.put_nowait(latest)

            async def send():
                try:
                    while True:
                        message = await queue.get()
                        try:
                            await asyncio.wait_for(ws.send_str(message), timeout=2)
                        finally:
                            queue.task_done()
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
                                    if pkt.get("cmd", "").split(":")[0] == "DANMU_MSG":
                                        info = pkt.get("info") or []
                                        text = info[1] if len(info) > 1 else ""
                                        sender = info[2] if len(info) > 2 and isinstance(info[2], list) else []
                                        user = next((value for value in sender[:2] if value), None)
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

        async def now_playing(request):
            with self._now_playing_lock:
                return web.json_response(self._now_playing)

        app = web.Application()
        app.router.add_get("/", page)
        app.router.add_get("/obs_hud.html", page)
        app.router.add_get("/ws", websocket)
        app.router.add_post("/vote", post_vote)
        app.router.add_get("/now-playing", now_playing)
        runner = web.AppRunner(app, shutdown_timeout=1)
        await runner.setup()
        danmaku_session = danmaku_task = None
        if self.room_id:
            import aiohttp
            danmaku_session = aiohttp.ClientSession()
            danmaku_task = asyncio.create_task(bilibili_danmaku(danmaku_session, self.room_id))
        try:
            await web.TCPSite(runner, "127.0.0.1", port).start()
            print(f"HUD ready: http://127.0.0.1:{port}/?layout=deck (overlay: ?layout=overlay)", flush=True)
            while not self.stopped.is_set():
                self.finish_vote_if_due()
                while not clients and self.pending:
                    update = self.pending.popleft()
                    if isinstance(update, Event):
                        update.set()
                        continue
                    waiting = update
                    latest = None
                changed = self.primary and self.primary.dirty.is_set()
                if not clients or (waiting is None and not self.pending and not changed):
                    await asyncio.sleep(.025)
                    continue
                if waiting is not None:
                    item, waiting = waiting, None
                elif self.pending:
                    item = self.pending.popleft()
                else:
                    item = {"type": "primary_poll"}
                if isinstance(item, Event):
                    await asyncio.gather(*(queue.join() for queue in tuple(clients.values())))
                    item.set()
                    continue
                try:
                    event = item if isinstance(item, dict) else await asyncio.to_thread(self._decision, *item)
                    if self.primary:
                        self.primary.dirty.clear()
                        event = {**event, "nextPrimary": self.primary.snapshot()}
                    message = json.dumps(event, ensure_ascii=False, allow_nan=False)
                    if event["type"] != "primary_poll":
                        latest = message
                except Exception:
                    LOG.exception("Could not build OBS HUD event")
                    continue
                for queue in clients.values():
                    if queue.full():
                        queue.get_nowait()
                        queue.task_done()
                    queue.put_nowait(message)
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
    hud.primary = PrimaryPoll({name: name for name in ("乌萨斯", "莱塔尼亚", "炎", "维多利亚", "谢拉格", "叙拉古")})
    for step in range(1, 10**9):
        game, rnd = 1 + (step - 1) // 32, 1 + ((step - 1) // 8) % 4
        hp = 4 if rnd >= 3 else 12
        if step % 32 == 1:
            hud.primary.take()
            hud.primary.start()
            hud.phase(game, 1, "new_game", "新对局")
        elif step % 32 == 0:
            hud.record_result(won=(game % 3 != 0))
        elif step % 8 in (0, 7):
            phase, label = ("battle", "开战") if step % 8 == 7 else ("settlement", "结算")
            if phase == "battle":
                hud.forecast(game, rnd, hp, (0, 3.5, 1, 4)[rnd - 1])
            hud.phase(game, rnd, phase, f"第 {rnd} 回合{label}")
        else:
            hud.cast_vote(random.choice(list(hud.primary.labels)), user=f"mock-{step}")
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
                "board": [
                    {"row": 1, "col": 2, "name": "银灰", "golden": rnd >= 3, "tier": 5},
                    {"row": 2, "col": 3, "name": "玛恩纳", "golden": False, "tier": 4},
                    {"row": 1, "col": 4, "name": "塞雷娅", "golden": False, "tier": 3},
                    {"row": 2, "col": 5, "name": "伊桑", "golden": rnd >= 2, "tier": 2},
                ],
                "bonds": [
                    {"id": "ursusShip", "name": "乌萨斯", "count": 4, "tier": 2, "layers": rnd * 12, "primary": True},
                    {"id": "assaultShip", "name": "突袭", "count": 3, "tier": 1, "layers": rnd * 8, "primary": False},
                    {"id": "skillfulShip", "name": "灵巧", "count": 2, "tier": 1, "layers": 6, "primary": False},
                    {"id": "miraShip", "name": "奇迹", "count": 2, "tier": 0, "layers": 0, "primary": False},
                ],
                "shopProbs": {
                    "slots": {"0": prob[1] if refresh else prob[0], "1": .04, "2": .01, "3": .01},
                    "refresh": prob[0] if refresh else prob[1],
                    "end": prob[2],
                    "chosen": "refresh" if refresh else "slot:0",
                },
                "threats": {"fly": 3 if rnd >= 2 else 0, "elite": 1 if rnd >= 3 else 0, "boss": 1 if rnd == 4 else 0, "total": 12 + rnd * 2},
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

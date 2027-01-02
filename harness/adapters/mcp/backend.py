"""MCP ScreenState protocol and transport. No checkpoint-specific features or masks."""
import json
import shlex
import subprocess
import time
import urllib.request

from ...catalog import load
from ...core.actions import ACT, HAND, TEMP, action_name, owned, purchase_space
from ...core.errors import Stop
from ...planning.layout import permits, piece_features
from ..profiles import MCP_PROFILE
from ..contract import (
    INPUTS,
    SHOP_COMMANDS,
    Capabilities,
    DecisionBackend,
    Prediction,
    indexed_command,
)


# Keep enumerated skill choices separate from legacy actions and manual moves (200–202).
SKILL_BASE = 210


def choices(st, kind, only):
    """Preserve stable IDs while excluding unavailable shop actions."""
    own = st["self"]
    shop = own.get("shop") or {}
    if kind == "command":
        for i, card in enumerate((own.get("commandDraft") or {}).get("cards") or []):
            yield SKILL_BASE + i, dict(name="commandChoice", slot=i, effectId=card["effectId"])
    elif kind == "card":
        sp = st["match"]["sp"]
        for i, card in enumerate(sp["cards"]):
            if card and not card.get("soldOut") and (sp.get("taken") or {}).get(str(card.get("idx"))) is None:
                yield ACT["CARD"] + i, dict(name="card", slot=i)
    elif only is not None or kind == "reward":
        for i, offer in enumerate(shop["rewardOffer"]["slots"]):
            if offer and not offer.get("sold"):
                yield ACT["REWARD"] + i, dict(name="reward", slot=i)
    elif kind == "prep":
        offer = own.get("activeCommand")
        if offer and "targets" in offer:
            for i, target in enumerate(offer["targets"]):
                yield SKILL_BASE + i, dict(name="command", effectId=offer["effectId"], targetUid=target["uid"])
        elif offer and offer.get("bandId"):
            yield SKILL_BASE, dict(name="clickCommand", bandId=offer["bandId"], cost=offer["currentCost"])
        funds = own.get("funds")

        def affordable(price):
            return type(price) is int and price >= 0 and (funds is None or price <= funds)

        for i in range(ACT["BUY"]):
            if i == ACT["REFRESH"] and not affordable(shop.get("refreshPrice")):
                continue
            if i == ACT["LEVEL"]:
                if not affordable(shop.get("upgradePrice")):
                    continue
                if shop.get("maxLevel") and (shop.get("level") or 0) >= shop["maxLevel"]:
                    continue
            command = indexed_command(i, st)
            if i == ACT["FREEZE"]:
                command["frozen"] = not shop.get("frozen")
            yield i, command
        for i, offer in enumerate(shop.get("slots") or []):
            if (offer and offer.get("id") and not offer.get("sold") and affordable(offer.get("price"))
                    and purchase_space(own, offer.get("kind"))):
                yield ACT["BUY"] + i, dict(name="buy", slot=i)
        for i, piece in enumerate(owned(own)):
            if piece and piece.get("kind", "chess") == "chess" and not HAND <= i < HAND + TEMP:
                yield ACT["SELL"] + i, dict(name="sell", uid=piece["uid"])


def legal_actions(st, kind, only=None, make_room=False):
    return [dict(id=i, name=action_name(i) if i < SKILL_BASE else f"{cmd['name']}{i - SKILL_BASE}", command=cmd)
            for i, cmd in choices(st, kind, only) if not make_room or cmd["name"] == "sell"]


def validate_move(own, piece, to, gd=None):
    """Validate landing tiles and the change in occupied deployment slots."""
    board = own.get("board") or []
    hand = own.get("hand") or []
    tiles = own.get("deployTiles")
    source = (piece["row"], piece["col"]) if piece in board else None
    if source is None and piece not in hand:
        raise Stop("只能移动手牌或场上单位")

    def landing(unit, tile):
        if tiles is None:
            return
        key = f"{tile[0]},{tile[1]}"
        if key not in tiles:
            raise Stop(f"坐标 ({key}) 不在本次可部署区域。请从 state.self.deployTiles 选择行,列。")
        if unit.get("kind", "chess") != "chess":
            return
        record = (gd or load()).chess(unit.get("id"))
        if not record or (record.get("chessType") == "DIY" and not record.get("position")):
            return
        if not permits(tiles, piece_features(record), tile):
            raise Stop(f"{record['name']} 不能部署到该地形 {tile}")

    def check_capacity(incoming, outgoing):
        # A summon neither occupies nor frees an operator slot.
        if not incoming or incoming.get("kind", "chess") != "chess":
            return
        if outgoing and outgoing.get("kind", "chess") == "chess":
            return
        count, cap = own.get("deployCount"), own.get("deployCap")
        if type(count) is int and type(cap) is int and count >= cap:
            raise Stop("部署人数已满，请与场上干员换位或先撤下一名干员")

    if to["area"] == "hand":
        if source is None:
            raise Stop("真机不支持手牌之间移动")
        idx = to["idx"]
        other = hand[idx] if idx < len(hand) else None
        check_capacity(other, piece)
    else:
        dest = (to["row"], to["col"])
        landing(piece, dest)
        other = next((p for p in board if p and (p["row"], p["col"]) == dest), None)
        if source is None:
            check_capacity(piece, other)
    if source and other and other is not piece and other.get("kind") == "chess":
        landing(other, source)


def decode(result, legal, own, prep, make_room=False, *, gd=None):
    data = result if isinstance(result, dict) else {"action": result}
    value = data.get("actionId")
    if value is None:
        value = data.get("command", data.get("action"))
    for item in legal:
        if ((type(value) is int and value == item["id"]) or value == item["name"]
                or value == item["command"]):
            return item["id"], item["command"]
    if prep and isinstance(value, dict) and (not make_room or value.get("name") == "move"):
        name = value.get("name")
        pieces = {p["uid"]: p for p in owned(own) if p}
        if value == {"name": "ready"}:
            return 0, value
        if name == "destroy" and value.get("uid") in pieces:
            return 202, value
        if name == "equip" and value.get("itemUid") in pieces and value.get("targetUid") in pieces:
            slot = value.get("replaceSlot", 0)
            if "replaceSlot" not in value or (type(slot) is int and 0 <= slot < len(
                    pieces[value["targetUid"]].get("items") or [])):
                return 201, value
        if name == "move" and type(value.get("uid")) is int and value["uid"] in pieces:
            to = value.get("to")
            if isinstance(to, dict):
                hand = to.get("area") == "hand" and type(to.get("idx")) is int and 0 <= to["idx"] < HAND
                board = (to.get("area") == "board" and all(type(to.get(k)) is int for k in ("row", "col"))
                         and value.get("dir") in ("LEFT", "RIGHT", "UP", "DOWN"))
                if hand or board:
                    validate_move(own, pieces[value["uid"]], to, gd)
                    return 200, value
    raise Stop(f"MCP returned an unavailable action: {result!r}")


class McpDecisionBackend(DecisionBackend):
    """External / MCP decision backend supporting stdio MCP servers, HTTP JSON-RPC, or a Python callback."""

    log_subdir = "mcp"

    def checkpoint_ref(self):
        return "mcp"

    def __init__(self, handler=None, *, command: str | None = None, url: str | None = None,
                 tool: str = "decide_action"):
        self.handler = handler
        self.command = command
        self.url = url
        self.tool = tool or "decide_action"
        self._prep_lp = {}
        self._proc = None
        self._rpc_id = 0

    def configure(self, gd):
        super().configure(gd)
        self.targets = MCP_PROFILE.openings(gd)

    @property
    def capabilities(self):
        return Capabilities("mcp", INPUTS + ("actionContext", "legalActions", "deployTiles",
                                             "activeCommand", "commandDraft"), (),
                            SHOP_COMMANDS + ("end", "ready", "move", "equip", "destroy",
                                             "command", "clickCommand", "commandChoice"),
                            commander="mcp-solo", bond_group="mcp-solo", solo_draft=True, regulation=MCP_PROFILE.levels,
                            targets=getattr(self, "targets", None))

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
            result = self.handler(payload)
            while isinstance(result, dict) and "lineupRequest" in result:
                from .analysis import evaluate

                reply = {"lineupReply": result["lineupRequest"]}
                try:
                    reply["result"] = evaluate(payload, result["plans"])
                except (ValueError, LookupError, TypeError, OSError) as exc:
                    reply["error"] = str(exc)
                result = self.handler(reply)
            return result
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

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def choose_opening(self, phase, state, options):
        self._prep_lp.clear()
        from .guides import opening_recommendations
        from .brief import opening_brief

        legal = [dict(id=i, name=f"{phase}{i}", command=cmd) for i, cmd in enumerate(options)]
        try:
            guides = opening_recommendations(state, self.gd, options)
        except (OSError, ValueError, TypeError, LookupError, AttributeError):
            guides = []
        payload = dict(brief=opening_brief(state, self.gd, legal), screen=phase, round=0,
                       state=state, ctx={"guideRecommendations": guides},
                       legalActions=legal, only=None, selectedUid=None)
        action, _ = decode(self._request(payload), legal, state["self"], False)
        return action

    def decide(self, st, kind, *, ctx, only=None, selected_uid=None, **kwargs):
        start = time.perf_counter()
        make_room = bool(kwargs.get("make_room"))
        legal = legal_actions(st, kind, only, make_room)
        payload = dict(screen=kind, round=st["match"]["round"], state=st,
                       ctx={k: sorted(v) if isinstance(v, set) else v for k, v in vars(ctx).items()},
                       legalActions=legal, selectedUid=selected_uid,
                       only=[only.start, only.stop] if only is not None else None)
        if make_room:
            payload["ctx"]["makeRoom"] = "手牌已满，游戏拒绝了免费招募。本次只能出售或移动干员。"
        if getattr(self, "gd", None) is not None and payload["round"]:
            from .guides import recommendations
            from .brief import decision_brief

            rnd, lp = payload["round"], st["self"].get("lp")
            if self._prep_lp and rnd < max(self._prep_lp):
                self._prep_lp.clear()
            if kind == "prep" and lp is not None:
                self._prep_lp[rnd] = lp
            payload = {"brief": decision_brief(st, self.gd, legal, self._prep_lp.get(rnd - 1)), **payload}

            try:
                suggestions = recommendations(st, self.gd)
            except (OSError, ValueError, TypeError, LookupError, AttributeError):
                suggestions = []
            if suggestions:
                payload["ctx"]["guideRecommendations"] = suggestions
        result = self._request(payload)
        action, command = decode(result, legal, st["self"], kind == "prep" and only is None,
                                 make_room, gd=getattr(self, "gd", None))
        label = command["name"] if action >= 200 or command["name"] == "ready" else action_name(action)
        row = dict(screen=kind, round=payload["round"], decision=kind, action=label, actionId=action,
                   itemUid=selected_uid, backend="mcp", legal=[item["name"] for item in legal],
                   state=st, inferMs=round((time.perf_counter() - start) * 1000, 1))
        if make_room:
            row["makeRoom"] = True
        return Prediction(action, row, command)

    def _request(self, payload):
        # Give in-process clients exactly the same detached JSON as HTTP and stdio.
        result = self._call_mcp_tool(json.loads(json.dumps(payload)))
        request = result.get("command") if isinstance(result, dict) else None
        if isinstance(request, dict) and request.get("name") == "guide_context":
            from tools.guide_rag.guide_mcp import call, local_index

            # A lookup is read-only. Continue this same decision with the original
            # state and legal actions; only the final command reaches the game.
            try:
                brief = call(local_index(), "guide_context", {**request, "round": payload["round"] or 1})
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                brief = "本次攻略不可用，请根据当前局面直接选择动作。"
            payload["ctx"]["guideResult"] = brief
            result = self._call_mcp_tool(json.loads(json.dumps(payload)))
            followup = result.get("command") if isinstance(result, dict) else None
            if isinstance(followup, dict) and followup.get("name") == "guide_context":
                raise Stop("本次决策已返回攻略，请选择一个游戏动作。")
        return result

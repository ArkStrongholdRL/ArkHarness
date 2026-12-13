"""Decision backend interface, local policy inference backend, and MCP adapter hook."""

import hashlib
import json
import shlex
import subprocess
import time
import urllib.request
from pathlib import Path

import numpy as np

from .dynamic_upper import encode_dynamic
from .encode.encoder import ACT, Ctx, Encoder, action_name as base_action_name
from .encode.plan import Plan
from .encode.ppo20_contract import NEWSIM_DATA_ID
from .encode.ppo20_encoder import PPO20Encoder
from .execution import mask_unverified_prep_actions
from .ledger import Retry, Stop
from .policy import CKPT, Policy


class DecisionBackend:
    """Abstract decision interface decoupled from device/MaaFW execution."""

    beta = False
    dynamic_upper = False
    newsim = False

    def configure(self, gd) -> None:
        pass

    def check_width(self) -> None:
        pass

    def decorate_screen_state(self, st: dict, state) -> None:
        pass

    def ensure_plan(self, st: dict, *, ctx: Ctx, preview, sc, state, acting: bool, save) -> None:
        pass

    def action_name(self, action: int) -> str:
        return base_action_name(action)

    def prep_command(self, action, row, state):
        """Translate a policy index into the parameters accepted by the execution graph."""
        name = self.action_name(action).rstrip("0123456789")
        if name == "sell":
            piece = Encoder.owned(state["self"])[action - ACT["SELL"]]
            if not piece:
                raise Stop("Empty sale source")
            return dict(name=name, uid=piece["uid"])
        if name == "buy":
            return dict(name=name, slot=action - ACT["BUY"])
        if name == "freeze":
            return dict(name=name, frozen=True)
        return dict(name=name)

    def checkpoint_ref(self):
        return CKPT.resolve()

    def close(self) -> None:
        pass

    def probe_info(self) -> dict:
        return {"backend": type(self).__name__}

    def decide(self, st: dict, kind: str, *, ctx: Ctx, preview, sc, state, acting: bool, save,
               telemetry=None, overrides: bool = False, preferred_fn=None,
               only: slice | None = None, selected_uid: str | None = None):
        raise NotImplementedError


class LocalPolicyBackend(DecisionBackend):
    """Local PyTorch policy + feature encoder backend."""

    def __init__(self, policy: Policy, *, gd=None):
        self.policy = policy
        self.beta = policy.spec.get("upperEquip") is True
        self.dynamic_upper = "dynamicUpper" in policy.spec
        self.newsim = policy.spec["dataId"] == NEWSIM_DATA_ID
        self.enc = None
        self.plan = None
        if gd is not None:
            self.configure(gd)
            self.check_width()

    def configure(self, gd) -> None:
        self.enc = (PPO20Encoder(gd, self.policy.spec, dynamic_upper=self.dynamic_upper)
                    if self.beta else Encoder(gd))
        self.plan = Plan(gd, self.enc.vocab.bond_ids, pair=self.beta)

    def check_width(self) -> None:
        if self.dynamic_upper:
            return  # The native sidecar validates the complete training contract at startup.
        if self.enc.dim + self.plan.width != self.policy.dim or self.enc.A != self.policy.actions:
            raise Stop("The policy checkpoint input or action width does not match the live encoder")

    def checkpoint_ref(self):
        return self.policy.checkpoint

    def probe_info(self) -> dict:
        return {
            "backend": "local",
            "checkpoint": str(self.policy.checkpoint),
            "device": "cpu",
            "dataId": self.policy.spec["dataId"],
            "obs": self.policy.dim,
            "actions": self.policy.actions,
        }

    def decorate_screen_state(self, st: dict, state) -> None:
        S = st["self"]
        if self.beta:
            S["policyPlan"] = state.policy_plan if self.dynamic_upper else self.plan.plan_of(st)
            st["config"]["upperEquipPolicy"] = True
        if self.dynamic_upper:
            st["config"]["dynamicUpperPolicy"] = True

    def action_name(self, action: int) -> str:
        if self.beta:
            starts = self.policy.spec["act"]
            if action >= starts["UPPER_TARGET"]:
                return f"upper_target{action - starts['UPPER_TARGET']}"
            if action >= starts["UPPER_EQUIP"]:
                return f"upper_equip{action - starts['UPPER_EQUIP']}"
        return base_action_name(action)

    def prep_command(self, action, row, state):
        if self.beta and action >= self.policy.spec["act"]["UPPER_EQUIP"]:
            slot = action - self.policy.spec["act"]["UPPER_EQUIP"]
            return dict(name="selectEquipment", itemUid=self.enc.owned(state["self"])[slot]["uid"])
        return super().prep_command(action, row, state)

    def target_command(self, action, state, item_uid):
        starts = self.policy.spec["act"]
        if action == starts["END"]:
            return dict(name="cancel")
        target = self.enc.owned(state["self"])[action - starts["UPPER_TARGET"]]
        return dict(name="equip", itemUid=item_uid, targetUid=target["uid"])

    def encode_r4(self, st: dict, ctx: Ctx, *, sc, state, acting: bool, save,
                  selected_uid=None, training_mask=None):
        from .opening import MULTI_MODES

        bond_choice = st["match"].get("bondChoice") or {}
        in_multi = (st.get("config") or {}).get("modeId") in MULTI_MODES
        plan_ready = (isinstance(st["match"].get("drawnDisabledBonds"), list) if in_multi
                      else bond_choice.get("picked") is not None and isinstance(st["match"].get("disabledBonds"), list))
        obs, mask, training, plan = encode_dynamic(
            sc, self.enc, self.policy.spec, st, ctx, selected_uid=selected_uid,
            plan_ready=plan_ready,
        )
        if training_mask is not None:
            training_mask[:] = training
        if plan != state.policy_plan:
            state.policy_plan = plan
            st["self"]["policyPlan"] = plan
            if acting:
                save()
        return obs, mask, ctx

    def encode(self, st: dict, ctx: Ctx, *, preview, sc, state, acting: bool, save,
               selected_uid=None, training_mask=None):
        for e, pe in zip(st["self"]["nextEnemies"], preview or []):
            e["t"] = pe.get("t", 0)  # the rebuilt spawn time (template)
        if self.dynamic_upper:
            return self.encode_r4(st, ctx, sc=sc, state=state, acting=acting, save=save,
                                  selected_uid=selected_uid, training_mask=training_mask)
        obs = np.zeros(self.enc.dim + self.plan.width, np.float32)
        plan = self.plan.plan_of(st)
        options = {"plan": plan, "selected_uid": selected_uid, "training_mask": training_mask} if self.beta else {}
        _, mask = self.enc.encode(st, ctx, obs[: self.enc.dim], **options)
        obs[self.enc.dim:] = self.plan.obs(st, plan)
        vals = {}
        if ctx.kind == "card":
            for i, c in enumerate((st["match"].get("sp") or {}).get("cards") or []):
                if c and c.get("kind") == "bounty":
                    vals[("card", i)] = sc.request("killChance", st, card=c)["p"]
        self.enc.fill_kill_chance(obs, ctx.kind, st, vals)
        return obs, mask, ctx

    def ensure_plan(self, st: dict, *, ctx: Ctx, preview, sc, state, acting: bool, save) -> None:
        if self.dynamic_upper and state.policy_plan is None:
            self.encode(st, ctx, preview=preview, sc=sc, state=state, acting=acting, save=save)

    def decide(self, st: dict, kind: str, *, ctx: Ctx, preview, sc, state, acting: bool, save,
               telemetry=None, overrides: bool = False, preferred_fn=None,
               only: slice | None = None, selected_uid: str | None = None):
        failed_layers = [b["bondId"] for b in (st["self"].get("bonds") or []) if b.get("layerReadFailed")]
        if failed_layers:
            raise Retry(f"Unverified bond layers: {', '.join(failed_layers)}")
        t0 = time.perf_counter()
        training_mask = np.zeros(self.enc.A, np.uint8) if self.beta else None
        obs, mask, ctx = self.encode(st, ctx, preview=preview, sc=sc, state=state, acting=acting, save=save,
                                     selected_uid=selected_uid, training_mask=training_mask)
        masked = []
        preferred = None
        if kind == "prep" and only is None:
            masked = mask_unverified_prep_actions(mask, st["self"])
            if self.beta:
                start = self.policy.spec["act"]["UPPER_EQUIP"]
                for i in np.flatnonzero(self.enc.rows(obs, "upperItem")[:, 0]):
                    if not mask[start + i]:
                        reason = ("requires two prep actions" if ctx.actions + 2 > self.enc.max_actions
                                  else "no verified rack source and executable target")
                        masked.append({"action": self.action_name(start + i), "reason": reason})
        elif self.beta and kind == "target":
            start = self.policy.spec["act"]["UPPER_TARGET"]
            masked.extend(
                {"action": self.action_name(start + i), "reason": "live execution or overlay restriction"}
                for i in np.flatnonzero(self.enc.rows(obs, "upperTarget")[:, 0]) if not mask[start + i]
            )
        if training_mask is not None:
            mask &= training_mask
        if kind == "prep" and only is None and preferred_fn is not None:
            preferred = preferred_fn(st, mask)
        if only is not None:
            allowed = np.zeros_like(mask)
            allowed[only] = mask[only]
            mask = allowed
            if not mask.any():
                raise Stop("No visible reward can be taken")
        if self.dynamic_upper and not mask.any():
            raise Stop(f"No executable R4 action for {kind}")
        capture = [] if telemetry is not None else None
        if preferred is not None:
            a = preferred
        elif capture is None:
            a = int(self.policy.act(obs[None], mask[None])[0])
        else:
            a = int(self.policy.act(obs[None], mask[None], capture=capture)[0])
        if telemetry is not None:
            telemetry.update(mask=mask, capture=capture, obs=obs, dim=self.enc.dim,
                             cardStart=self.enc.blocks.get("cards", (None,))[0],
                             bondIds=self.plan.bond_ids, bandList=self.enc.vocab.band_list,
                             allowChoice=kind == "card" and only is None and preferred is None)
        legal = [self.action_name(i) for i in np.nonzero(mask)[0]]
        row = {
            "screen": kind,
            "round": st["match"]["round"],
            "decision": kind if preferred is None else "buy income doll",
            "action": self.action_name(a),
            "actionId": a,
            "itemUid": selected_uid,
            "dataId": self.policy.spec["dataId"],
            "overrides": bool(overrides),
            "legal": legal,
            "obsHash": hashlib.sha1(obs.tobytes()).hexdigest()[:12],
            "ctx": {**ctx.__dict__, "masked": masked},
            "state": st,
            "inferMs": round((time.perf_counter() - t0) * 1000, 1),
        }
        if training_mask is not None:
            row["trainingLegalActionIds"] = np.flatnonzero(training_mask).tolist()
            row["executableActionIds"] = np.flatnonzero(mask).tolist()
        return a, row


class McpDecisionBackend(DecisionBackend):
    """External / MCP decision backend supporting stdio MCP servers, HTTP JSON-RPC, or a Python callback."""

    def __init__(self, handler=None, *, command: str | None = None, url: str | None = None,
                 tool: str = "decide_action", newsim: bool = False):
        self.handler = handler
        self.command = command
        self.url = url
        self.tool = tool or "decide_action"
        self.newsim = newsim
        self.enc = None
        self._proc = None
        self._rpc_id = 0

    def configure(self, gd) -> None:
        self.enc = Encoder(gd)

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
            return self.handler(payload)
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

    def _legal_actions(self, st: dict, ctx: Ctx, only: slice | None):
        if self.enc is None:
            return [], None
        obs = np.zeros(self.enc.dim, np.float32)
        _, mask = self.enc.encode(st, ctx, obs)
        if ctx.kind == "prep" and only is None:
            mask_unverified_prep_actions(mask, st["self"])
        if only is not None:
            allowed = np.zeros_like(mask)
            allowed[only] = mask[only]
            mask = allowed
            if not mask.any():
                raise Stop("No visible reward can be taken")
        legal = [{"id": int(i), "name": self.action_name(int(i))} for i in np.nonzero(mask)[0]]
        return legal, mask

    def _resolve_action(self, result, legal: list[dict]) -> int:
        if isinstance(result, int):
            return result
        if isinstance(result, dict):
            if "actionId" in result and result["actionId"] is not None:
                return int(result["actionId"])
            name = result.get("action")
            if isinstance(name, str):
                by_name = {item["name"]: item["id"] for item in legal}
                if name in by_name:
                    return by_name[name]
                for i in range(self.enc.A if self.enc is not None else 256):
                    if self.action_name(i) == name:
                        return i
        raise Stop(f"MCP tool {self.tool!r} returned invalid action: {result!r}")

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def decide(self, st: dict, kind: str, *, ctx: Ctx, preview, sc, state, acting: bool, save,
               telemetry=None, overrides: bool = False, preferred_fn=None,
               only: slice | None = None, selected_uid: str | None = None):
        failed_layers = [b["bondId"] for b in (st["self"].get("bonds") or []) if b.get("layerReadFailed")]
        if failed_layers:
            raise Retry(f"Unverified bond layers: {', '.join(failed_layers)}")
        t0 = time.perf_counter()
        legal, mask = self._legal_actions(st, ctx, only)
        if kind == "prep" and only is None and preferred_fn is not None and mask is not None:
            preferred = preferred_fn(st, mask)
            if preferred is not None:
                return int(preferred), {
                    "screen": kind, "round": st["match"]["round"], "decision": "buy income doll",
                    "action": self.action_name(int(preferred)), "actionId": int(preferred),
                    "itemUid": selected_uid, "backend": "mcp",
                    "legal": [item["name"] for item in legal], "state": st,
                    "inferMs": round((time.perf_counter() - t0) * 1000, 1),
                }
        payload = {
            "screen": kind,
            "round": st["match"]["round"],
            "state": st,
            "ctx": ctx.__dict__,
            "legalActions": legal,
            "selectedUid": selected_uid,
            "only": [only.start, only.stop] if only is not None else None,
        }
        result = self._call_mcp_tool(payload)
        action = self._resolve_action(result, legal)
        if mask is not None and not (0 <= action < len(mask) and mask[action]):
            raise Stop(f"MCP tool {self.tool!r} chose illegal action {action} ({self.action_name(action)})")
        row = {
            "screen": kind,
            "round": st["match"]["round"],
            "decision": kind,
            "action": self.action_name(action),
            "actionId": action,
            "itemUid": selected_uid,
            "backend": "mcp",
            "legal": [item["name"] for item in legal],
            "state": st,
            "inferMs": round((time.perf_counter() - t0) * 1000, 1),
        }
        return action, row


def create_decision_backend(policy: Policy | None = None, *, backend: str = "local",
                            mcp_handler=None, mcp_command: str | None = None,
                            mcp_url: str | None = None, mcp_tool: str = "decide_action",
                            newsim: bool = False) -> DecisionBackend:
    if backend == "mcp":
        return McpDecisionBackend(mcp_handler, command=mcp_command, url=mcp_url,
                                  tool=mcp_tool, newsim=newsim)
    if policy is None:
        raise Stop("Local policy backend requires a Policy checkpoint")
    from .strong import StrongBackend, StrongPolicy
    if isinstance(policy, StrongPolicy):
        return StrongBackend(policy)
    return LocalPolicyBackend(policy)

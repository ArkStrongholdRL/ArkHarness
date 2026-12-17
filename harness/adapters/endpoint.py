"""Direct model endpoint backend: a tool-calling loop over the MCP decision protocol.

Everything the MCP adapter builds (legal actions, brief, guide recommendations, decode validation, opening choice) is
reused unchanged. Only the transport differs: this backend drives the model itself and exposes the same read-only tools
plus the decision tools. Wire formats: OpenAI chat/completions, Anthropic Messages, Gemini generateContent.

Internal turns are provider neutral:
  {"role": "user", "text"} | {"role": "assistant", "text", "calls": [{id, name, args}], "raw": native}
  {"role": "tool", "results": [{id, name, text}]}
"""
import json
import os
import time
import urllib.error
import urllib.request
from collections import deque

from ..core.errors import Stop
from .mcp import McpDecisionBackend, decode
from .mcp_analysis import ANALYSIS_TOOLS, evaluate, inspect_catalog

MAX_TURNS = 10
MAX_TOOL_TEXT = 8000
LOOKUPS = {"search_guides", "get_guide", "bond_lineups", "guide_context"}
INSPECTS = {tool["name"] for tool in ANALYSIS_TOOLS} - {"evaluate_lineup"}
RECOVERABLE = (OSError, ValueError, LookupError, TypeError, AttributeError, Stop)
EMPTY = "（无输出）"


def _guide_tools():
    from tools.guide_rag.guide_mcp import DECISIONS, PLAYBOOK, TOOLS, call, local_index
    return DECISIONS, PLAYBOOK, TOOLS, call, local_index


# --- OpenAI chat/completions ---------------------------------------------------------------------------------------

def _openai_request(base, model, key, system, tools, turns):
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    messages = [{"role": "system", "content": system}]
    for turn in turns:
        if turn["role"] == "user":
            messages.append({"role": "user", "content": turn["text"]})
        elif turn["role"] == "assistant":
            messages.append(turn["raw"])
        else:
            messages += [{"role": "tool", "tool_call_id": r["id"], "content": r["text"]} for r in turn["results"]]
    body = {"model": model, "messages": messages, "tool_choice": "auto", "tools": [
        {"type": "function", "function": dict(name=t["name"], description=t["description"], parameters=t["schema"])}
        for t in tools]}
    return url, ({"Authorization": f"Bearer {key}"} if key else {}), body


def _openai_parse(reply):
    message = reply["choices"][0]["message"]
    calls = [{"id": c.get("id", ""), "name": c["function"]["name"], "args": c["function"].get("arguments") or "{}"}
             for c in message.get("tool_calls") or ()]
    return {"role": "assistant", "text": message.get("content") or "", "calls": calls,
            "raw": {k: v for k, v in message.items() if v is not None}}


# --- Anthropic Messages --------------------------------------------------------------------------------------------

def _anthropic_request(base, model, key, system, tools, turns):
    url = base if base.endswith("/messages") else base + "/messages"
    messages = []
    for turn in turns:
        if turn["role"] == "user":
            messages.append({"role": "user", "content": turn["text"]})
        elif turn["role"] == "assistant":
            messages.append({"role": "assistant", "content": turn["raw"]})
        else:
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": r["id"], "content": r["text"]} for r in turn["results"]]})
    body = {"model": model, "max_tokens": 4096, "system": system, "messages": messages,
            "tool_choice": {"type": "auto"},
            "tools": [dict(name=t["name"], description=t["description"], input_schema=t["schema"]) for t in tools]}
    headers = {"anthropic-version": "2023-06-01"}
    if key:
        headers["x-api-key"] = key
    return url, headers, body


def _anthropic_parse(reply):
    blocks = reply["content"]
    calls = [{"id": b["id"], "name": b["name"], "args": b.get("input") or {}} for b in blocks if b["type"] == "tool_use"]
    text = "".join(b.get("text", "") for b in blocks if b["type"] == "text")
    return {"role": "assistant", "text": text, "calls": calls,
            "raw": blocks or [{"type": "text", "text": EMPTY}]}


# --- Gemini generateContent ----------------------------------------------------------------------------------------

GEMINI_KEYS = {"type", "format", "description", "nullable", "enum", "properties", "required", "items",
               "minItems", "maxItems", "minimum", "maximum", "anyOf"}


def _gemini_schema(node):
    """Gemini accepts an OpenAPI subset: no oneOf, additionalProperties, uniqueItems, default or typeless enums."""
    if isinstance(node, list):
        return [_gemini_schema(n) for n in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        key = "anyOf" if key == "oneOf" else key
        if key == "properties":
            out[key] = {k: _gemini_schema(v) for k, v in value.items()}
        elif key in GEMINI_KEYS:
            out[key] = _gemini_schema(value)
    if "enum" in out and "type" not in out:
        out["type"] = "string"
    if isinstance(out.get("type"), str):
        out["type"] = out["type"].upper()
    return out


def _gemini_request(base, model, key, system, tools, turns):
    url = base if ":generateContent" in base else f"{base}/models/{model}:generateContent"
    contents = []
    for turn in turns:
        if turn["role"] == "user":
            contents.append({"role": "user", "parts": [{"text": turn["text"]}]})
        elif turn["role"] == "assistant":
            contents.append({"role": "model", "parts": turn["raw"]})
        else:
            contents.append({"role": "user", "parts": [
                {"functionResponse": {"name": r["name"], "response": {"result": r["text"]}}} for r in turn["results"]]})
    declarations = []
    for t in tools:
        item = dict(name=t["name"], description=t["description"])
        schema = _gemini_schema(t["schema"])
        if schema.get("properties"):  # Gemini rejects an empty object schema
            item["parameters"] = schema
        declarations.append(item)
    body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
            "tools": [{"functionDeclarations": declarations}],
            "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}}}
    return url, ({"x-goog-api-key": key} if key else {}), body


def _gemini_parse(reply):
    parts = reply["candidates"][0]["content"].get("parts") or []
    calls = [{"id": p["functionCall"].get("id") or f"call{i}", "name": p["functionCall"]["name"],
              "args": p["functionCall"].get("args") or {}}
             for i, p in enumerate(parts) if "functionCall" in p]
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    # Raw parts keep thought signatures, which Gemini 3 requires on the next turn.
    return {"role": "assistant", "text": text, "calls": calls, "raw": parts or [{"text": EMPTY}]}


# name: (default base URL, default key env, build request, parse reply)
FORMATS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", _openai_request, _openai_parse),
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY", _anthropic_request, _anthropic_parse),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta", "GEMINI_API_KEY", _gemini_request, _gemini_parse),
}


class EndpointDecisionBackend(McpDecisionBackend):
    """Model endpoint (OpenAI, Anthropic or Gemini wire format) as a decision backend."""

    def __init__(self, url: str | None, model: str | None, *, api_format: str = "openai",
                 key_env: str | None = None, newsim: bool = True, timeout: float = 180):
        super().__init__(self._converse, newsim=newsim)
        if api_format not in FORMATS:
            raise Stop(f"未知的 endpoint 格式 {api_format!r}，可选 {', '.join(FORMATS)}")
        self.format = api_format
        default_base, default_key, self._build, self._parse = FORMATS[api_format]
        self.endpoint = (url or default_base).rstrip("/")
        self.model = model
        self.key_env = key_env or default_key
        self.timeout = timeout
        self._history = deque(maxlen=12)
        self._last_round = 0
        self.on_transcript = None  # optional callable(record); one record per decision

    def probe_info(self) -> dict:
        return {"backend": "endpoint", "transport": "http", "format": self.format, "model": self.model,
                "configured": bool(self.model)}

    # --- HTTP ---------------------------------------------------------------------------------------------------

    def _post(self, url, headers, body):
        headers = {"Content-Type": "application/json", **headers}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        for attempt in range(3):
            request = urllib.request.Request(url, data, headers)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                detail = error.read()[:500].decode("utf-8", "replace")
                if (error.code in (408, 429, 529) or error.code >= 500) and attempt < 2:
                    time.sleep(2 ** attempt * 2)
                    continue
                raise Stop(f"模型端点返回 HTTP {error.code}: {detail}") from error
            except (OSError, ValueError) as error:  # URLError, timeouts, resets, bad JSON
                if attempt < 2:
                    time.sleep(2 ** attempt * 2)
                    continue
                raise Stop(f"模型端点不可用: {error}") from error

    def _turn(self, system, tools, turns):
        if not self.model:
            raise Stop("endpoint 后端需要配置 live.endpoint_model")
        key = os.environ.get(self.key_env)
        url, headers, body = self._build(self.endpoint, self.model, key, system, tools, turns)
        start = time.perf_counter()
        reply = self._post(url, headers, body)
        try:
            turn = self._parse(reply)
        except (KeyError, IndexError, TypeError, AttributeError) as error:
            raise Stop(f"模型端点返回格式无法识别: {str(reply)[:300]}") from error
        turn["ms"] = round((time.perf_counter() - start) * 1000)
        turn["usage"] = reply.get("usage") or reply.get("usageMetadata")
        return turn

    # --- tools --------------------------------------------------------------------------------------------------

    def _tools(self, prep):
        decisions, _, tools, _, _ = _guide_tools()
        names = {t["name"] for t in decisions}
        out = []
        for tool in [*ANALYSIS_TOOLS, *tools]:
            name = tool["name"]
            if name in names and name != "choose_action" and not prep:
                continue
            schema = tool["inputSchema"]
            if name == "evaluate_lineup":
                if not prep:
                    continue
                schema = dict(schema, required=[],
                              properties={k: v for k, v in schema["properties"].items() if k != "decisionId"})
            out.append(dict(name=name, description=tool["description"], schema=schema))
        return out

    def _run_tool(self, name, args, payload):
        _, _, _, call, local_index = _guide_tools()
        if name == "evaluate_lineup":
            result = evaluate(self._sidecar, payload, args.get("plans", []))
        elif name in INSPECTS:
            result = inspect_catalog(name, args.get("query"))
        elif name in LOOKUPS:
            result = call(local_index(), name, args)
        else:
            raise ValueError("未知工具")
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return text[:MAX_TOOL_TEXT]

    # --- one decision -------------------------------------------------------------------------------------------

    def _prompt(self, payload):
        if payload["round"] < self._last_round:
            self._history.clear()
        self._last_round = payload["round"]
        view = {k: payload.get(k) for k in ("screen", "round", "only", "selectedUid", "ctx", "legalActions", "state")}
        parts = [payload.get("brief") or ""]
        if self._history:
            parts.append("此前动作（旧→新）：" + "；".join(self._history))
        parts.append("当前局面 JSON：\n" + json.dumps(view, ensure_ascii=False, separators=(",", ":")))
        parts.append("先按需查询，再调用一个决策工具提交本次动作。")
        return "\n\n".join(p for p in parts if p)

    def _converse(self, payload):
        trace = None
        if self.on_transcript:
            trace = dict(t=time.time(), model=self.model, format=self.format, round=payload["round"],
                         screen=payload["screen"], steps=[], outcome=None)
        start = time.perf_counter()
        try:
            return self._decide(payload, trace)
        except Stop as error:
            if trace:
                trace["outcome"] = {"stop": str(error)}
            raise
        finally:
            if trace:
                trace["totalMs"] = round((time.perf_counter() - start) * 1000)
                try:
                    self.on_transcript(trace)
                except OSError:
                    pass  # diagnostics must never stop a match

    def _decide(self, payload, trace):
        decisions, playbook, _, call, _ = _guide_tools()
        decision_names = {t["name"] for t in decisions}
        legal, own = payload["legalActions"], payload["state"]["self"]
        prep = payload["screen"] == "prep" and payload.get("only") is None
        tools = self._tools(prep)
        turns = [{"role": "user", "text": self._prompt(payload)}]
        if trace:
            trace["prompt"] = turns[0]["text"]
        for _ in range(MAX_TURNS):
            turn = self._turn(playbook, tools, turns)
            turns.append(turn)
            step = None
            if trace:
                step = dict(ms=turn["ms"], usage=turn["usage"], text=turn["text"],
                            calls=[{"name": c["name"], "args": c["args"]} for c in turn["calls"]], results=[])
                trace["steps"].append(step)
            if not turn["calls"]:
                turns.append({"role": "user", "text": "请调用决策工具提交一个合法动作，不要只回复文字。"})
                continue
            results = []
            for item in turn["calls"]:
                name = item["name"]
                try:
                    args = json.loads(item["args"]) if isinstance(item["args"], str) else item["args"]
                    if not isinstance(args, dict):
                        raise ValueError("参数必须是 JSON 对象")
                    if name in decision_names:
                        action = json.loads(call(None, name, args))
                        decode(action, legal, own, prep)
                        self._history.append(f"R{payload['round']} {name} {json.dumps(args, ensure_ascii=False)}")
                        if trace:
                            trace["outcome"] = {"action": action}
                        return action
                    text = self._run_tool(name, args, payload)
                except RECOVERABLE as error:
                    text = f"错误：{error}。动作未提交，请改选。" if name in decision_names else f"错误：{error}"
                results.append({"id": item["id"], "name": name, "text": text})
                if step:
                    step["results"].append({"name": name, "text": text[:2000]})
            turns.append({"role": "tool", "results": results})
        raise Stop(f"模型端点 {MAX_TURNS} 轮内未提交有效动作")

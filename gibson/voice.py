"""Voice commands for UFotW: "Gibson, give Vivian two Destiny", "Gibson, spend 3 Power from Samantha".

The live transcriber (gibson/listen.py) spots the wake word and posts the words after it to
POST /ufotw/voice. Here a local LLM (MTPLX, OpenAI-compatible) turns the text into a list of atomic
changes, constrained by a JSON schema whose enums are the active characters and the pools they can hold.
The LLM only extracts (who, what, gain/spend/set, how many); code checks and applies the change, because
the model can't be trusted with arithmetic (see the hold-resolver benchmark).
"""
import json
import os
import re
import time

import httpx

LLM_URL = os.getenv("GIBSON_LLM_URL", "http://127.0.0.1:8888/v1/chat/completions")
# Default: whatever model the server is serving (so switching models in the MTPLX app needs no change here).
# Benchmarked 2026-12-01: Qwen3.6-35B-A3B is as accurate as Qwen3.8-27B and ~2x faster; 4B/9B make mistakes.
LLM_MODEL = os.getenv("GIBSON_LLM_MODEL")
LLM_TIMEOUT = float(os.getenv("GIBSON_LLM_TIMEOUT", "20"))

# Named pools that any character may gain even if they don't hold any yet.
COMMON_POOLS = ["Power", "Plan"]
PLAYBOOK_HOLD_MAX = 6

SYSTEM = """You turn spoken game-master commands into changes to a Monster of the Week style game's numbers.
The text comes from speech recognition, so expect mishearings: "spin"/"spent" mean "spend", "to"/"too" can
mean "two", "for" can mean "four", and names may be misspelled (match them to the closest character).

Return every change the speaker asks for, in order. For each change:
- character: who it applies to. Use "Everyone" for all characters, "Game" for Doom.
- field: which value changes.
- change: "gain" (give, add, gains, plus, +), "spend" (spend, use, lose, take away, remove, minus, -) or "set" (set to, has, make it).
- amount: a whole number. "a"/"an"/"one" = 1. "all" with spend means set to 0.

Only use a field the speaker actually said (allowing for mishearings such as "in tell" for Intel). Never pick a
field just because the character has it: "give Clem one in" names no field, so it is no change.
If the text is not a command to change one of these values, or you can't tell who or what, return no changes."""


def hold_names_from_moves(moves):
    """playbook -> its hold's name, from the start-of-episode move ("hold 3 Sorcery"). Mirrors static/ufotw/hold.js."""
    names = {}
    for m in moves:
        desc = m.get("description") or ""
        if m.get("type") != "starting" or not re.search(r"start of each episode", desc, re.I):
            continue
        hit = re.search(r"[Hh]old 3 ([A-Z][\w']*)", desc)
        if hit and m.get("playbook"):
            names[m["playbook"]] = hit.group(1)
    return names


def character_fields(c, hold_names):
    """Every value a voice command may change on character c: display name -> current value."""
    fields = {}
    hn = hold_names.get(c["playbook"])
    if hn:
        fields[hn] = c.get("playbook_hold") or 0
    hold = c.get("hold") or {}
    if isinstance(hold, str):
        hold = json.loads(hold or "{}")
    for name in COMMON_POOLS:
        fields.setdefault(name, hold.get(name, 0))
    for name, v in hold.items():
        fields.setdefault(name, v)
    fields["Intel"] = c.get("intel") or 0
    fields["Gear"] = c.get("gear") or 0
    fields["XP"] = c.get("xp") or 0
    return fields


def build_request(text, chars, hold_names, doom):
    """Chat request (with a response schema) for the LLM."""
    lines, all_fields = [], []
    for c in chars:
        f = character_fields(c, hold_names)
        all_fields += [k for k in f if k not in all_fields]
        vals = ", ".join(f"{k} {v}" for k, v in f.items())
        lines.append(f"- {c['name']} ({c['playbook']}): {vals}")
    lines.append(f"- Game: Doom {doom}")
    fields = all_fields + ["Doom"]
    names = [c["name"] for c in chars] + ["Everyone", "Game"]
    schema = {
        "type": "object",
        "properties": {"changes": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {
                "character": {"type": "string", "enum": names},
                "field": {"type": "string", "enum": fields},
                "change": {"type": "string", "enum": ["gain", "spend", "set"]},
                "amount": {"type": "integer", "minimum": 0, "maximum": 20},
            },
            "required": ["character", "field", "change", "amount"],
            "additionalProperties": False,
        }}},
        "required": ["changes"],
        "additionalProperties": False,
    }
    user = "Characters and their current values:\n" + "\n".join(lines) + f"\n\nCommand: {text}"
    return {
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
        "temperature": 0,
        "max_tokens": 200,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": "changes", "strict": True, "schema": schema}},
    }


_served = {"model": None, "at": 0.0}


async def _model(client):
    if LLM_MODEL:
        return LLM_MODEL
    if not _served["model"] or time.monotonic() - _served["at"] > 30:
        r = await client.get(LLM_URL.replace("/chat/completions", "/models"))
        r.raise_for_status()
        _served.update(model=r.json()["data"][0]["id"], at=time.monotonic())
    return _served["model"]


async def extract_changes(text, chars, hold_names, doom):
    """Ask the LLM. Returns (changes, seconds, model)."""
    t = time.perf_counter()
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        req = build_request(text, chars, hold_names, doom)
        req["model"] = await _model(client)
        r = await client.post(LLM_URL, json=req)
        r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    return json.loads(content).get("changes", []), time.perf_counter() - t, req["model"]


def plan_change(ch, chars, hold_names, doom):
    """Turn one extracted change into concrete operations, or raise ValueError with a reason.

    chars: active characters (dicts) read under lock; doom: the current Doom.
    Returns a list of (character or None, key, new_value, summary). key is a hold pool key ('playbook',
    'intel', 'gear' or a named pool), 'xp', or 'doom' (character None).
    """
    who, field, change, amount = ch["character"], ch["field"], ch["change"], int(ch["amount"])
    if field == "Doom" or who == "Game":
        if field != "Doom":
            raise ValueError(f"the game has no {field}")
        new = _arith(doom, change, amount, "Doom")
        return [(None, "doom", new, f"Doom {doom} → {new}")]
    targets = chars if who == "Everyone" else [c for c in chars if c["name"] == who]
    if not targets:
        raise ValueError(f"no active character called {who}")
    ops = []
    for c in targets:
        fields = character_fields(c, hold_names)
        if field not in fields:
            if who == "Everyone":
                continue
            raise ValueError(f"{c['name']} has no {field}")
        cur = fields[field]
        new = _arith(cur, change, amount, f"{c['name']}'s {field}")
        if field == hold_names.get(c["playbook"]):
            key = "playbook"
            if new > PLAYBOOK_HOLD_MAX:
                raise ValueError(f"{c['name']} can hold at most {PLAYBOOK_HOLD_MAX} {field}")
        elif field in ("Intel", "Gear", "XP"):
            key = field.lower()
        else:
            key = field
        ops.append((c, key, new, f"{c['name']}: {field} {cur} → {new}"))
    if not ops:
        raise ValueError(f"nobody has {field}")
    return ops


def _arith(cur, change, amount, label):
    if change == "gain":
        return cur + amount
    if change == "spend":
        if amount > cur:
            raise ValueError(f"{label} is only {cur}, can't spend {amount}")
        return cur - amount
    return amount


def describe(ch):
    verb = {"gain": "+", "spend": "−", "set": "="}[ch["change"]]
    return f"{ch['character']} {ch['field']} {verb}{ch['amount']}"

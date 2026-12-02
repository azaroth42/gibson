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
from difflib import SequenceMatcher

import httpx

LLM_URL = os.getenv("GIBSON_LLM_URL", "http://127.0.0.1:8888/v1/chat/completions")
# Default: whatever model the server is serving (so switching models in the MTPLX app needs no change here).
# Benchmarked 2026-12-01: Qwen3.6-35B-A3B is as accurate as Qwen3.8-27B and ~2x faster; 4B/9B make mistakes.
LLM_MODEL = os.getenv("GIBSON_LLM_MODEL")
LLM_TIMEOUT = float(os.getenv("GIBSON_LLM_TIMEOUT", "20"))

# Named pools that any character may gain even if they don't hold any yet.
COMMON_POOLS = ["Power", "Plan"]
PLAYBOOK_HOLD_MAX = 6

CLOCK_SEGMENTS = 6

SYSTEM = """You turn spoken game-master commands into changes to a Monster of the Week style game's numbers.
The text comes from speech recognition, so expect mishearings: "spin"/"spent" mean "spend", "said"/"sets"/"seek"/
"sit" can mean "set", "to"/"too" can mean "two", "for" can mean "four", and names may be misspelled (match them to
the closest name listed).

Return every change the speaker asks for, in order. For each change:
- what: the words the speaker used for the thing that changes (e.g. "destiny", "dark fate", "doom").
- target: whose value or which clock. A character's name, "Everyone" for all characters, "Game" for Doom, or the
  clock's full name for a countdown clock.
- field: which value changes. For a countdown clock it is always "Segments".
- change: "gain" (give, add, gains, plus, advance, tick, mark, fill, +), "spend" (spend, use, lose, take away,
  remove, minus, -) or "set" (set to, has, make it, is at, is now).
- amount: a whole number. "a"/"an"/"one" = 1; "tick"/"advance" with no number = 1. "clear", "empty", "reset" and
  "spend all" mean set to 0.

Only use a field the speaker actually said (allowing for mishearings such as "in tell" for Intel). Never pick a
field just because the target has it: "give Clem one in" names no field, so it is no change.
A clock named after a character ("Vivian's Dark Fate") is a clock, not that character: its target is the clock.
Intel and Gear are hold pools, not possessions: giving someone an object ("give Vivian a sword") is "Other".
Stress, wounds, harm, stats, moves and items are not listed, so changes to them are "Other".
If the speaker clearly asks to change something that is not listed, return that change with field "Other".
If the text is not a command to change a value, or you can't tell who or what, return no changes."""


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


def build_request(text, chars, hold_names, doom, clocks=()):
    """Chat request (with a response schema) for the LLM."""
    lines, all_fields = [], []
    for c in chars:
        f = character_fields(c, hold_names)
        all_fields += [k for k in f if k not in all_fields]
        vals = ", ".join(f"{k} {v}" for k, v in f.items())
        lines.append(f"- {c['name']} ({c['playbook']}): {vals}")
    lines.append(f"- Game: Doom {doom}")
    for k in clocks:
        lines.append(f"- Countdown clock \"{k['name']}\": Segments {k['filled']} of {CLOCK_SEGMENTS}")
    fields = all_fields + ["Doom"] + (["Segments"] if clocks else []) + ["Other"]
    targets = [c["name"] for c in chars] + ["Everyone", "Game"] + [k["name"] for k in clocks]
    schema = {
        "type": "object",
        "properties": {"changes": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {
                "what": {"type": "string", "maxLength": 40},
                "target": {"type": "string", "enum": targets},
                "field": {"type": "string", "enum": fields},
                "change": {"type": "string", "enum": ["gain", "spend", "set"]},
                "amount": {"type": "integer", "minimum": 0, "maximum": 20},
            },
            "required": ["what", "target", "field", "change", "amount"],
            "additionalProperties": False,
        }}},
        "required": ["changes"],
        "additionalProperties": False,
    }
    user = "Current values:\n" + "\n".join(lines) + f"\n\nCommand: {text}"
    return {
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
        "temperature": 0,
        "max_tokens": 300,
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


async def extract_changes(text, chars, hold_names, doom, clocks=()):
    """Ask the LLM. Returns (changes, seconds, model)."""
    t = time.perf_counter()
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        req = build_request(text, chars, hold_names, doom, clocks)
        req["model"] = await _model(client)
        r = await client.post(LLM_URL, json=req)
        r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    return json.loads(content).get("changes", []), time.perf_counter() - t, req["model"]


def _says_clock(said, clock, chars):
    """Does the command say "clock" or name the clock itself ("dark fate", not just "Vivian")?"""
    said = re.sub(r"[^a-z0-9 ]", " ", (said or "").lower())
    if re.search(r"\bclocks?\b", said):
        return True
    people = {c["name"].lower() for c in chars}
    own = [w for w in re.findall(r"[a-z0-9]+", clock["name"].lower().replace("'s", ""))
           if w not in people and w not in ("the", "of", "a")]
    words = said.split()
    close = lambda w: any(x.startswith(w) or SequenceMatcher(None, w, x).ratio() >= 0.6 for x in words)
    return bool(own) and all(close(w) for w in own)   # "dark faith" still names "Dark Fate"


def plan_change(ch, chars, hold_names, doom, clocks=(), said=None):
    """Turn one extracted change into concrete operations, or raise ValueError with a reason.

    chars, clocks: active characters and countdown clocks (dicts) read under lock; doom: the current Doom.
    Returns a list of (kind, obj, key, new_value, summary): kind 'char' (obj a character; key a hold pool key
    'playbook', 'intel', 'gear' or a named pool, or 'xp'), 'doom' (obj None) or 'clock' (obj a clock, key 'filled').
    """
    who, field, change, amount = ch["target"], ch["field"], ch["change"], int(ch["amount"])
    what = (ch.get("what") or field).strip()
    if field == "Other":
        raise ValueError(f"“{what}” isn't something voice commands can change")
    clock = next((k for k in clocks if k["name"] == who), None)
    if clock or field == "Segments":
        if not clock:
            raise ValueError(f"{who} isn't a countdown clock")
        if field != "Segments":
            raise ValueError(f"{clock['name']} is a clock; it has no {field}")
        if said is not None and not _says_clock(said, clock, chars):
            raise ValueError(f"“{what}” isn't something voice commands can change "
                             f"(to change the {clock['name']} clock, say its name or “clock”)")
        new = _arith(clock["filled"], change, amount, clock["name"])
        if new > CLOCK_SEGMENTS:
            raise ValueError(f"{clock['name']} has only {CLOCK_SEGMENTS} segments")
        return [("clock", clock, "filled", new, f"{clock['name']}: {clock['filled']} → {new} of {CLOCK_SEGMENTS}")]
    if field == "Doom" or who == "Game":
        if field != "Doom":
            raise ValueError(f"the game has no {field}")
        new = _arith(doom, change, amount, "Doom")
        return [("doom", None, "doom", new, f"Doom {doom} → {new}")]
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
        ops.append(("char", c, key, new, f"{c['name']}: {field} {cur} → {new}"))
    if not ops:
        raise ValueError(f"nobody has {field}")
    return ops


def _arith(cur, change, amount, label):
    if change != "set" and amount == 0:
        raise ValueError("no amount given")
    if change == "gain":
        return cur + amount
    if change == "spend":
        if amount > cur:
            raise ValueError(f"{label} is only {cur}, can't spend {amount}")
        return cur - amount
    return amount


def describe(ch):
    verb = {"gain": "+", "spend": "−", "set": "="}[ch["change"]]
    field = ch.get("what") if ch["field"] == "Other" else ch["field"]
    return f"{ch['target']} {field} {verb}{ch['amount']}"

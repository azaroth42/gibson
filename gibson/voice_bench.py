"""Benchmark voice-command extraction against an LLM server (no Gibson server or database needed).

    python -m gibson.voice_bench                                   # GIBSON_LLM_URL / its served model, both formats
    python -m gibson.voice_bench --url http://127.0.0.1:1235/v1/chat/completions --format canonical
    python -m gibson.voice_bench --model qwen4-35b-a3b-oq4e-mtp --out results.json

Runs the cases in voice_bench_cases.json: 34 typed commands, 30 commands cut off by a pause (which must change
nothing), and 35 commands the wake-word spotter sent during the 2026-12-03 table session, hand-labelled. The table
chatter it also sent (42 lines that must change nothing) is private, so it isn't in the repo: it's added from
recordings/voice_bench_local_cases.json when that file exists (141 cases in all). Each
reply goes through voice.plan_change with the said-check, exactly as the server applies it, and is scored on the
resulting values:
  correct  the values end up as expected (equivalent answers count: "spend 4 of 4" = "set 0")
  missed   nothing changed but something should have (harmless: the GM says it again)
  wrong    some value ends up different (the bad case: the sheet is silently wrong)
"raw" scores the same replies without the said-check, to show how often the model itself proposes a bad change.
Each format runs the cases twice and keeps the second (warm) pass's timings.
"""
import argparse
import asyncio
import copy
import json
import statistics
import time
from pathlib import Path

import httpx

from . import voice

CASES = Path(__file__).with_name("voice_bench_cases.json")
LOCAL_CASES = Path(__file__).resolve().parent.parent / "recordings" / "voice_bench_local_cases.json"   # gitignored
COLUMNS = {"playbook": "playbook_hold", "intel": "intel", "gear": "gear", "xp": "xp"}


def outcome(changes, text, state, said=True):
    """Apply changes in order to a copy of the state, as the server does -> {(name, key): new value}."""
    chars, clocks, doom = copy.deepcopy(state["characters"]), copy.deepcopy(state["clocks"]), state["doom"]
    res = {}
    for ch in changes:
        try:
            ops = voice.plan_change(ch, chars, state["hold_names"], doom, clocks, said=text if said else None)
        except (ValueError, KeyError, TypeError):
            continue
        for kind, obj, key, new, _ in ops:
            if kind == "doom":
                doom = new; res[("Game", "doom")] = new
            elif kind == "clock":
                obj["filled"] = new; res[(obj["name"], "filled")] = new
            else:
                if key in COLUMNS:
                    obj[COLUMNS[key]] = new
                else:
                    obj["hold"][key] = new
                res[(obj["name"], key)] = new
    return res


def verdict(got, case, state, said=True):
    mine = outcome(got, case["text"], state, said)
    for exp in case["accept"]:
        want = [dict(what=f, target=t, field=f, change=c, amount=a) for t, f, c, a in exp]
        if mine == outcome(want, case["text"], state, said):
            return "correct"
    return "missed" if not mine else "wrong"


async def run(fmt, url, model, doc):
    state, rows = doc["state"], []
    async with httpx.AsyncClient(timeout=120) as client:
        for rep in range(2):
            rows = []
            for case in doc["cases"]:
                req = voice.build_request(case["text"], state["characters"], state["hold_names"], state["doom"],
                                          state["clocks"], fmt=fmt)
                req["model"] = model
                t = time.perf_counter()
                r = await client.post(url, json=req)
                dt = time.perf_counter() - t
                body, err, got = r.json(), None, []
                try:
                    got = voice.parse_changes(body["choices"][0]["message"]["content"], req)
                except Exception as e:
                    err = f"{e.__class__.__name__}: {e} {r.text[:200]}"
                rows.append(dict(kind=case["kind"], text=case["text"], got=got, err=err, s=round(dt, 3),
                                 tokens=(body.get("usage") or {}).get("completion_tokens"),
                                 verdict=verdict(got, case, state), raw=verdict(got, case, state, said=False)))
    return rows


def report(fmt, model, rows):
    print(f"\n{model}  format={fmt}")
    for kind in ("typed", "fragment", "table", None):
        rs = [r for r in rows if kind in (None, r["kind"])]
        n = lambda v, k="verdict": sum(r[k] == v for r in rs)
        print(f"  {kind or 'ALL':9} {n('correct'):3}/{len(rs)} correct, {n('missed')} missed, {n('wrong')} wrong"
              f"   (raw, without the said-check: {n('wrong', 'raw')} wrong)")
    w = sorted(r["s"] for r in rows if r["got"])
    e = [r["s"] for r in rows if not r["got"]]
    toks = [r["tokens"] for r in rows if r["got"] and r["tokens"]]
    if w:
        print(f"  time, reply with a change: median {statistics.median(w):.2f}s, p90 {w[int(.9 * len(w))]:.2f}s"
              + (f", {statistics.median(toks):.0f} tokens" if toks else ""))
    if e:
        print(f"  time, empty reply: median {statistics.median(e):.2f}s")
    errs = sum(1 for r in rows if r["err"])
    if errs:
        print(f"  {errs} requests failed, e.g. {next(r['err'] for r in rows if r['err'])}")
    for r in rows:
        if r["verdict"] != "correct":
            got = "; ".join(f"{c['target']} {c['field']} {c['change']} {c['amount']}" for c in r["got"]) or "-"
            print(f"    {r['verdict']:7} {r['text'][:60]!r} -> {got}")


async def main_async(args):
    doc = json.load(open(CASES))
    if LOCAL_CASES.exists():
        doc["cases"] += json.load(open(LOCAL_CASES))["cases"]
    print(f"{len(doc['cases'])} cases" + (f" (including {LOCAL_CASES.relative_to(LOCAL_CASES.parent.parent)})"
                                          if LOCAL_CASES.exists() else ""))
    async with httpx.AsyncClient(timeout=10) as client:
        model = args.model or await voice._model(client)
    formats = voice.FORMATS if args.format == "both" else (args.format,)
    out = {}
    for fmt in formats:
        rows = await run(fmt, args.url, model, doc)
        report(fmt, model, rows)
        out[fmt] = rows
    if args.out:
        json.dump(dict(model=model, url=args.url, results=out), open(args.out, "w"), indent=1)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Benchmark voice-command extraction against an LLM server.")
    ap.add_argument("--url", default=voice.LLM_URL, help=f"chat completions URL (default {voice.LLM_URL})")
    ap.add_argument("--model", help="model id (default: the one the server has loaded)")
    ap.add_argument("--format", choices=voice.FORMATS + ("both",), default="both")
    ap.add_argument("--out", help="write every reply and verdict to this JSON file")
    args = ap.parse_args(argv)
    voice.LLM_URL = args.url   # so the served-model lookup asks the same server
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()

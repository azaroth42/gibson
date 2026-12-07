"""A readable session log from an offline transcript, made by a local LLM (after python -m gibson.offline).

    python -m gibson.session_log recordings/2026-12-03-ufotw-real
    python -m gibson.session_log recordings/2026-12-03-ufotw-real --terms "Provost, Neve=Niamh=the fairy queen"
    python -m gibson.offline recordings/2026-12-03-ufotw-real --log                              # the same, after transcribing

Three steps, each cached in <session>/offline/ (--redo fixes|log|summary|all reruns them):

 1. Name and game-term fixes (term_fixes.json). The LLM lists places where the recogniser wrote a sound-alike
    word for a name or game term ("progress" for an NPC called Provost, "spin one Doom" for "spend one Doom").
    Code applies a fix only when every changed word becomes a known name or term that sounds like the word it
    replaces, so it can't rewrite anything else. Known names and terms: the context terms the offline pass used
    (which include the session terms entered on the GM panel), --terms, the players' and characters' names, and
    names that recur capitalised in the transcript. A new NPC's name is fixed best when it's in the session terms.
    Utterances marked reviewed on the review page are left alone.
 2. The log (session_log.jsonl, session_log.html). Code groups each speaker's consecutive utterances into turns,
    so the LLM can't merge different people's words. The LLM tags each turn OOC (table chatter), IC (play) or
    SYS (mechanics, rolls, pools, commands to Gibson), may drop "uh"/"um" and stutters, may move a word or two
    across a turn boundary, and marks words that look misheard. Code checks it kept the words (it sometimes
    drops whole lines) and redoes a chunk in halves when it didn't.
 3. The in-game transcript (in_game.txt: the IC and SYS turns, table chatter left out), and from it a summary of
    the session's events with a list of the player and non-player characters (session_summary.md). The LLM writes
    notes on each ~5000-word part, given the previous part's notes, then one summary from all the notes
    (session_summary_notes.txt keeps them, to check where something came from).

On 2026-12-03 (3 h, Qwen4 35B-A3B 8-bit in LM Studio): fixes take about 30 s and the log about 10 min. On a reviewed
5 min stretch the log keeps the speakers as they were (an earlier version that let the LLM merge lines lost 3
points of speaker accuracy). An LLM rewrite doesn't fix misheard words: Qwen4, Opus and Gemini all left the word
error rate where it was, so the review page is still how to correct words.

The log uses the review page's corrections where there are any, and the speaker names set there.

LLM: an OpenAI-style /v1/completions endpoint serving a Qwen model (default LM Studio on :1235; GIBSON_LOG_LLM_URL
or --url). The prompt is built in Qwen's chat format with an empty think block, because LM Studio can't turn this
model's reasoning off through its chat API, and with reasoning on it loops on long outputs.
"""
import argparse
import asyncio
import hashlib
import html
import json
import os
import re
import sys
import time
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from string import Template

import httpx

from . import voice
from .review import ROOT, ensure_review_audio, load_doc

LLM_URL = os.getenv("GIBSON_LOG_LLM_URL", "http://127.0.0.1:1235/v1/completions")
PAGE = ROOT / "static" / "review" / "session_log.html"
CMD_WORDS = ["Gibson", "Done", "spend", "gain", "set", "remove", "add", "give", "take"]
FIX_CHUNK, FIX_BEFORE, FIX_AFTER = 4000, 300, 40      # words, words, utterances
LOG_CHUNK, LOG_BEFORE, LOG_AFTER = 1500, 300, 8       # words, words, turns
TURN_GAP = 8.0       # same speaker after a pause this long (s) starts a new turn
MIN_KEPT = 0.95
# the wake word: making a word "Gibson" would put a command in the log that nobody gave (players also talk to
# other assistants: "Gemini, remove plus one Plan" was really said)
NEVER_FIX_TO = {"gibson"}      # a log chunk keeping fewer of its words than this is redone in halves


def norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower().replace("’", "'"))


def fmt_t(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}"


def pkey(s):
    """Rough phonetic key: consonant classes, vowels dropped after the first letter."""
    s = re.sub(r"[^a-z]", "", s.lower())
    s = re.sub(r"^kn|^gn|^pn", "n", s)
    s = s.replace("ph", "f").replace("ck", "k").replace("mh", "v").replace("bh", "v").replace("th", "t").replace("sh", "s")
    out = []
    for i, ch in enumerate(s):
        c = {"c": "K", "k": "K", "q": "K", "g": "K", "b": "P", "p": "P", "d": "T", "t": "T", "f": "F", "v": "F",
             "s": "S", "z": "S", "x": "S", "m": "N", "n": "N", "l": "L", "r": "R", "j": "J"}.get(ch)
        if c is None:
            c = "A" if i == 0 else None
        if c and (not out or out[-1] != c):
            out.append(c)
    return "".join(out)


def sounds_alike(a, b):
    """Same first sound and similar consonants: knee/Neve, progress/Provost, grip/Gravity; not Lynn/Vivian."""
    ka, kb = pkey(a), pkey(b)
    return bool(ka and kb) and ka[0] == kb[0] and (SequenceMatcher(None, ka, kb).ratio() >= 0.5
                                                   or ka.startswith(kb) or kb.startswith(ka))


def short_name(label, names):
    return (names.get(label) or label).split(" (")[0]


def describe_table(names):
    """'Rob is the GM. Andy plays Vivian, ...' from review-page names like 'Rob (GM)', 'Andy (Vivian)'."""
    gm, players = [], []
    for label in sorted(names):
        m = re.match(r"^(.*?)\s*\((.*)\)$", names[label])
        if not m:
            continue
        (gm if m[2].strip().upper() == "GM" else players).append((m[1], m[2]))
    out = " ".join(f"{p} is the GM." for p, _ in gm)
    if players:
        out += " " + ", ".join(f"{p} plays {c}" for p, c in players) + "."
    return out.strip()


def game_text(names):
    return ("Urban Fantasy of the Week (a Monster of the Week style tabletop role-playing game), recorded by one "
            f"microphone in the middle of the table. {describe_table(names)} Players give voice commands to \"Gibson\", "
            "the table's assistant that keeps the resource pools: \"Gibson, spend one Plan from Samantha. Done.\"")


def vocabulary(utts, names, meta, extra):
    """Names and terms a fix may produce: the offline pass's context terms, --terms, people and characters, and
    words that recur capitalised mid-sentence (NPCs, places) more often than lower-case."""
    terms = [t.strip() for t in re.sub(r".*Context terms: ", "", meta.get("prompt", "")).rstrip(".").split(",")]
    terms += [t.split("=")[0].strip() for t in (extra or "").split(",")]
    for v in names.values():
        m = re.match(r"^(.*?)\s*\((.*)\)$", v)
        terms += [m[1], m[2]] if m else [v]
    cap, low, spelt = Counter(), Counter(), {}
    for u in utts:
        prev = "."
        for w in u["text"].split():
            t = re.sub(r"[^A-Za-z']", "", w)
            if t and not prev.endswith((".", "?", "!")):
                (cap if t[0].isupper() else low)[t.lower()] += 1
                if t[0].isupper():
                    spelt.setdefault(t.lower(), t)
            prev = w
    skip = {"i", "im", "ill", "ive", "id", "okay", "ok"}
    terms += [spelt[w] for w, n in cap.most_common() if n >= 2 and low[w] < n and w not in skip and "'" not in w
              and len(w) > 2]
    terms += CMD_WORDS
    seen, out = set(), []
    for t in terms:
        if t and t.lower() != "gm" and t.lower() not in seen:
            seen.add(t.lower()); out.append(t)
    return out


# --- the LLM -----------------------------------------------------------------------------------------------------

def resolve_model(url, model):
    if model:
        return model
    voice.LLM_URL = url.replace("/v1/completions", "/v1/chat/completions")   # its served-model lookup asks this server

    async def ask():
        async with httpx.AsyncClient(timeout=10) as client:
            return await voice._model(client)
    return asyncio.run(ask())


class LLM:
    def __init__(self, url, model):
        self.url, self.model, self.client = url, model, httpx.Client(timeout=3600)

    def __call__(self, prompt, max_tokens):
        full = f"<|im_start|>user\n{prompt}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
        r = self.client.post(self.url, json={"model": self.model, "prompt": full, "temperature": 0,
                                             "max_tokens": max_tokens, "stop": ["<|im_end|>"]})
        r.raise_for_status()
        c = r.json()["choices"][0]
        return c["text"], c.get("finish_reason")


def chunks(sizes, size, before):
    """[(context start, first, end)] over items with these word counts: ~size words each, ~before words of context."""
    out, i = [], 0
    while i < len(sizes):
        j, n = i, 0
        while j < len(sizes) and n < size:
            n += sizes[j]; j += 1
        a, n = i, 0
        while a > 0 and n < before:
            a -= 1; n += sizes[a]
        out.append((a, i, j))
        i = j
    return out


# --- step 1: name and game-term fixes ----------------------------------------------------------------------------

FIX_PROMPT = """Below is a machine transcript of a session of {game}

The speech recogniser often writes a sound-alike ordinary word where someone said one of this game's names or terms:
{terms}
Examples: "spin one Doom" for "spend one Doom", "grip" for Gravity, "progress" for an NPC called Provost.

List each place in lines L{first} to L{last} where that happened. List a fix only when the transcript word makes no sense there and the name or term clearly does. Write names as they're spelt in the list. People also mention real things (other AI assistants, brands, films, the computer): leave those alone. The other lines are context.

Write one line per fix, exactly like this:
L<id>: <words as transcribed> -> <corrected words>
Write NONE if there are none.

Transcript:
{text}"""

FIX_LINE = re.compile(r"^L(\d+):\s*(.+?)\s*->\s*(.+?)\s*$", re.M)


def check_fix(heard, new, vocab):
    """None if the fix is allowed, 'case' for a capitalisation-only fix to a term, else why it's rejected.
    Every changed word must become a name or term that sounds like the word(s) it replaces."""
    a, b = heard.split(), new.split()
    changed = False
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, [norm(w) for w in a], [norm(w) for w in b], autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag != "replace":
            return "adds or drops words"
        pairs = list(zip(a[i1:i2], b[j1:j2])) if i2 - i1 == j2 - j1 else [(" ".join(a[i1:i2]), " ".join(b[j1:j2]))]
        for old, nw in pairs:
            why = _check_pair(old, nw, vocab)
            if why:
                return why
        changed = True
    if changed:
        return None
    if heard != new and any(v in norm(new.replace(" ", "")) for v in vocab if len(v) > 3):
        return "case"
    return "no change"


def _check_pair(old, nw, vocab):
    if norm(old) == norm(nw):
        return None
    key = norm(nw.replace(" ", "")).removesuffix("s").removesuffix("'")
    if key in NEVER_FIX_TO:
        return f"never changed to {nw!r}"
    if not any(key in (v, v.removesuffix("s")) for v in vocab):
        return f"{nw!r} is not a known name or term"
    strip = lambda x: re.sub(r"'s\b|s'(?=\W|$)", "", x)
    if not sounds_alike(strip(old), strip(nw)):
        return f"{old!r} doesn't sound like {nw!r}"
    return None


def same_characters(extra):
    """'Neve=Niamh=the fairy queen, Rowan=Rohan' -> [('Neve', ['Niamh', 'the fairy queen']), ('Rowan', ['Rohan'])]"""
    out = []
    for t in (extra or "").split(","):
        if "=" in t:
            name, *others = [x.strip() for x in t.split("=")]
            out.append((name, [o for o in others if o]))
    return out


def parse_aliases(extra):
    """{'niamh': 'Neve', 'rohan': 'Rowan'}: other one-word spellings of a name, replaced in the text. Longer names
    for a character ('the fairy queen') aren't replaced; they only tell the summary it's the same character."""
    return {norm(o): name for name, others in same_characters(extra) for o in others if " " not in o}


def cast_hint(extra):
    same = same_characters(extra)
    if not same:
        return ""
    return ("These are the same character, so write about each under the first name: "
            + "; ".join(" = ".join([n] + o) for n, o in same) + ".\n")


def apply_aliases(utts, toks, aliases, applied):
    for k, u in enumerate(utts):
        if u.get("reviewed"):
            continue
        for s, w in enumerate(toks[k]):
            m = re.match(r"^([\w'’]+?)(['’]s)?([.,?!;:]*)$", w)
            if m and norm(m[1]) in aliases:
                new = aliases[norm(m[1])] + (m[2] or "") + m[3]
                applied.append(dict(utt=k, id=u["id"], t=u["start"], speaker=u["speaker"], heard=w, new=new,
                                    case=False, alias=True))
                toks[k][s] = new


def term_fixes(utts, names, terms, llm, aliases=None):
    vocab = {norm(t.replace(" ", "")) for t in terms}
    game = game_text(names)
    toks = [u["text"].split() for u in utts]
    applied = []
    apply_aliases(utts, toks, aliases or {}, applied)
    speakers = {short_name(u["speaker"], names) for u in utts}
    prefix = re.compile(r"^(" + "|".join(re.escape(s) for s in speakers if s) + r"):\s*") if speakers else None
    rejected, t0 = [], time.perf_counter()
    for a, i, j in chunks([len(t) for t in toks], FIX_CHUNK, FIX_BEFORE):
        body = "\n".join(f"L{k} {short_name(utts[k]['speaker'], names)}: {' '.join(toks[k])}"
                         for k in range(a, min(len(utts), j + FIX_AFTER)))
        out, _ = llm(FIX_PROMPT.format(game=game, terms=", ".join(terms), first=i, last=j - 1, text=body), 2000)
        for m in FIX_LINE.finditer(out):
            k, heard, new = int(m[1]), m[2].strip("\"'"), m[3].strip("\"'")
            if prefix:
                heard, new = prefix.sub("", heard), prefix.sub("", new)
            rec = dict(utt=k, heard=heard, new=new)
            if not i <= k < j:
                rejected.append({**rec, "why": "outside the chunk"}); continue
            why = check_fix(heard, new, vocab)
            case = why == "case"
            why = None if case else why
            hit = None
            if not why:
                h = [norm(w) for w in heard.split()]
                for kk in (k, k - 1, k + 1, k - 2, k + 2):    # it sometimes gives a neighbouring line's number
                    if not 0 <= kk < len(utts) or utts[kk].get("reviewed"):
                        continue
                    ws = [norm(w) for w in toks[kk]]
                    s = next((s for s in range(len(ws) - len(h) + 1) if ws[s:s + len(h)] == h), None)
                    if s is not None:
                        hit = (kk, s); break
                if not hit:
                    why = "words not on the line (or it's reviewed)"
            if why:
                rejected.append({**rec, "why": why}); continue
            kk, s = hit
            old = toks[kk][s:s + len(heard.split())]
            tail = re.search(r"[.,?!]+$", old[-1])
            nw = new.split()
            nw[-1] = nw[-1].rstrip(".,?!") + (tail.group(0) if tail else "")
            toks[kk][s:s + len(old)] = nw
            applied.append(dict(utt=kk, id=utts[kk]["id"], t=utts[kk]["start"], speaker=utts[kk]["speaker"],
                                heard=" ".join(old), new=" ".join(nw), case=case))
        print(f"  fixes {fmt_t(utts[i]['start'])}-{fmt_t(utts[j - 1]['end'])}: "
              f"{sum(1 for f in applied if f['utt'] >= i)} applied", flush=True)
    return dict(applied=applied, rejected=rejected, seconds=round(time.perf_counter() - t0),
                texts=[" ".join(t) for t in toks])


# --- step 2: the log ---------------------------------------------------------------------------------------------

LOG_PROMPT = """Below is a machine transcript of part of a session of {game}

Each numbered turn is one person speaking. The diarizer sometimes puts the last word or two of one person's sentence at the start of the next person's turn, or the reverse.

For each turn from T{first} to T{last} (the other turns are context), write the turn back with a tag in front:
  OOC  out-of-character table chatter (food, tech, real life, jokes about the real world)
  IC   in-game discussion: players planning or describing what their characters do, or speaking in character; the GM narrating
  SYS  game mechanics: moves, rolls, dice, stats ("roll plus Sharp"), results ("that's a six"), advantage, choices from a move's list, spending or gaining pools (Plan, Power, Luck, Doom, XP, ...), and commands to Gibson. A turn about mechanics is SYS even when it's said in the middle of play.
Rules for the text:
- Keep the speaker's words. Don't paraphrase, summarise, correct grammar or add words. You may drop "uh"/"um" and stutter repeats ("the the").
- You may move one or two words to the neighbouring turn when they clearly finish or start that turn's sentence. Never move more.
- Wrap words that are probably misheard or make no sense in double brackets, with a guess after | when you have a good one: [[grit|Gravity?]]. Mark only words that really look wrong.

Write exactly one line per turn from T{first} to T{last}, in order, like these examples, and nothing else:
T12 IC: You get to the lake and the ghost is waiting for you.
T13 SYS: Gibson, spend one Plan from Samantha. Done.

Transcript:
{text}"""

TURN_LINE = re.compile(r"^T(\d+)\s+\[?(OOC|IC|SYS)\]?:?\s*(.*)$", re.M)
MARK = re.compile(r"\[\[([^|\]]*)(\|[^\]]*)?\]\]")
FILLERS = ("", "uh", "um")


def make_turns(utts, texts):
    turns = []
    for k, u in enumerate(utts):
        text = texts[k].strip()
        if not text:
            continue
        t = turns[-1] if turns else None
        if t and t["speaker"] == u["speaker"] and u["start"] - t["end"] < TURN_GAP:
            t["end"] = u["end"]; t["text"] += " " + text; t["utts"].append(k)
        else:
            turns.append(dict(start=u["start"], end=u["end"], speaker=u["speaker"], text=text, utts=[k]))
    return turns


def _content(text):
    return [norm(w) for w in MARK.sub(r"\1", text).split() if norm(w) not in FILLERS]


def log_chunk(turns, names, game, llm, a, i, j):
    body = "\n".join(f"T{k} [{fmt_t(turns[k]['start'])}] {short_name(turns[k]['speaker'], names)}: {turns[k]['text']}"
                     for k in range(a, min(len(turns), j + LOG_AFTER)))
    t0 = time.perf_counter()
    out, finish = llm(LOG_PROMPT.format(game=game, first=i, last=j - 1, text=body), 6000)
    got = {}
    for m in TURN_LINE.finditer(out):
        k = int(m[1])
        if i <= k < j and k not in got:
            got[k] = (m[2], m[3].strip())
    src = [w for k in range(i, j) for w in _content(turns[k]["text"])]
    hyp = [w for k in range(i, j) if k in got for w in _content(got[k][1])]
    kept = sum(b.size for b in SequenceMatcher(None, src, hyp, autojunk=False).get_matching_blocks()) / max(1, len(src))
    return got, dict(first=i, last=j - 1, turns=len(got), want=j - i, words=len(src), kept=round(kept, 3),
                     added=round((len(hyp) - kept * len(src)) / max(1, len(src)), 3),
                     s=round(time.perf_counter() - t0, 1), finish=finish)


def session_log(turns, names, llm):
    game = game_text(names)
    todo = chunks([len(t["text"].split()) for t in turns], LOG_CHUNK, LOG_BEFORE)
    got, report = {}, []
    while todo:
        a, i, j = todo.pop(0)
        g, r = log_chunk(turns, names, game, llm, a, i, j)
        if (r["kept"] < MIN_KEPT or r["turns"] < r["want"]) and j - i > 10:
            mid = (i + j) // 2
            print(f"  {fmt_t(turns[i]['start'])}: {r['turns']}/{r['want']} turns back, {100 * r['kept']:.0f}% of words "
                  "kept; redoing in halves", flush=True)
            todo[:0] = [(a, i, mid), (max(0, mid - 30), mid, j)]
            continue
        got.update(g); report.append(r)
        print(f"  log {fmt_t(turns[i]['start'])}: {r['turns']}/{r['want']} turns, {100 * r['kept']:.1f}% of words kept, "
              f"{r['s']:.0f}s", flush=True)
    out = []
    for k, t in enumerate(turns):
        tag, text = got.get(k, ("?", t["text"]))   # a turn it never wrote back keeps its words, untagged
        out.append(dict(t=round(t["start"], 2), end=round(t["end"], 2), speaker=t["speaker"],
                        name=names.get(t["speaker"]) or t["speaker"], tag=tag, text=text, source=t["text"],
                        utts=t["utts"]))
    return out, report


# --- step 3: in-game transcript, summary and characters ----------------------------------------------------------

PART_PROMPT = """Below is the in-game part of a session of {game}
Table chatter has been removed. Lines marked (mechanics) are rules, dice and resource pools. The transcript is machine-made, so some words, especially names, are misheard.
{so_far}{cast}
This is part {n} of {total} ({start} to {end}). Write notes on it in exactly these two sections, plain text:

EVENTS
- One short bullet per event (about 15 to 30 bullets), in order, starting with its time like [1:24]: who did what and what came of it, including rolls that mattered and their results. Tell it as the story, using the characters' names, not the players'.

CHARACTERS
- Name (PC, played by Andy / NPC): who they are, and what they did or what was learnt about them in this part.
List every named character who appears or is talked about, and unnamed ones who matter ("the ghost", "a security guard"). Gibson is the table's software assistant, not a character: leave it out. If a name looks like a mishearing of another name, use the likelier one.

Use only what's in the transcript. Don't invent or guess beyond it.

Transcript:
{text}"""

FINAL_PROMPT = """Below are notes on each part of a session of {game}

{cast}Write the session's summary and cast list in Markdown, exactly in this shape:

## What happened
The session's story in order, in a few paragraphs of plain prose: the situation, what the characters did, what they found out, the big moments and how the session ended. Use the characters' names. Mention the hour (like "around 1:20") at major turns.

## Player characters
- **Name** (played by X): who they are and what they did this session.

## Non-player characters
- **Name**: who they are, what they did, and how the PCs dealt with them. First seen [h:mm].

Gibson is the table's software assistant, not a character: leave it out. Merge the parts' notes: the same character may be spelt differently between parts, so list them once under the likelier name. Leave out characters only mentioned in passing. Use only what's in the notes.

Notes:
{notes}"""

PART_WORDS = 5000


def in_game_lines(entries, names):
    out = []
    for e in entries:
        if e["tag"] not in ("IC", "SYS"):
            continue
        text = MARK.sub(r"\1", e["text"]).strip()
        if text:
            out.append((e["t"], f"[{fmt_t(e['t'])}] {e['name']}{' (mechanics)' if e['tag'] == 'SYS' else ''}: {text}"))
    return out


def summarize(session, entries, names, llm, terms=None):
    off = session / "offline"
    lines = in_game_lines(entries, names)
    (off / "in_game.txt").write_text("\n".join(l for _, l in lines) + "\n")
    game = game_text(names)
    parts = [(i, j) for _, i, j in chunks([len(l.split()) for _, l in lines], PART_WORDS, 0)]
    notes, t0 = [], time.perf_counter()
    for n, (i, j) in enumerate(parts, 1):
        so_far = f"\nNotes on the part before this one, for context:\n{notes[-1]}\n" if notes else ""
        out, finish = llm(PART_PROMPT.format(game=game, so_far=so_far, cast=cast_hint(terms), n=n, total=len(parts), start=fmt_t(lines[i][0]),
                                             end=fmt_t(lines[j - 1][0]), text="\n".join(l for _, l in lines[i:j])), 6000)
        notes.append(f"PART {n} ({fmt_t(lines[i][0])} to {fmt_t(lines[j - 1][0])})\n{out.strip()}")
        print(f"  notes on part {n}/{len(parts)}: {len(out.split())} words, {finish}", flush=True)
    out, finish = llm(FINAL_PROMPT.format(game=game, cast=cast_hint(terms), notes="\n\n".join(notes)), 5000)
    md = (f"# {session.name}: session summary\n\n"
          f"*Written by {llm.model} from the in-game turns of the machine transcript (offline/in_game.txt); "
          "names and details may be misheard.*\n\n" + out.strip() + "\n")
    (off / "session_summary.md").write_text(md)
    (off / "session_summary_notes.txt").write_text("\n\n".join(notes) + "\n")
    print(f"  {len(lines)} in-game turns, {sum(len(l.split()) for _, l in lines)} words; summary {finish}, "
          f"{time.perf_counter() - t0:.0f}s", flush=True)


# --- the page ----------------------------------------------------------------------------------------------------

def render_text(text, fixes):
    out = html.escape(text)
    out = re.sub(r"\[\[([^|\]]*)\|([^\]]*)\]\]", lambda m: f'<span class="e" title="perhaps: {m[2]}">{m[1]}</span>', out)
    out = re.sub(r"\[\[([^\]]*)\]\]", lambda m: f'<span class="e" title="probably misheard">{m[1]}</span>', out)
    for f in fixes:
        if f["case"]:
            continue
        w = html.escape(f["new"].rstrip(".,?!"))
        tip = html.escape(f'transcribed as "{f["heard"]}"', quote=True)
        out = re.sub(rf"(?<![\w>]){re.escape(w)}(?!\w)", lambda m: f'<span class="fx" title="{tip}">{m[0]}</span>',
                     out, count=1)
    return out


def write_page(session, entries, fixes):
    by_utt = {}
    for f in fixes:
        by_utt.setdefault(f["utt"], []).append(f)
    rows, counts = [], Counter(e["tag"] for e in entries)
    for e in entries:
        here = [f for k in e["utts"] for f in by_utt.get(k, [])]
        rows.append(f'<div class="u" data-tag="{e["tag"]}"><span class="f {"Q" if e["tag"] == "?" else e["tag"]}">'
                    f'{e["tag"]}</span><span class="t" data-t="{e["t"]}">{fmt_t(e["t"])}</span>'
                    f'<span class="s">{html.escape(e["name"])}</span><span>{render_text(e["text"], here)}</span></div>')
    out = session / "offline" / "session_log.html"
    out.write_text(Template(PAGE.read_text()).substitute(
        title=html.escape(f"{session.name}: session log"), rows="\n".join(rows),
        counts=" · ".join(f"{k} {counts[k]}" for k in ("IC", "SYS", "OOC", "?") if counts[k])))
    return out


# --- main --------------------------------------------------------------------------------------------------------

def run(session, url=LLM_URL, model=None, terms=None, redo=()):
    off = session / "offline"
    doc = load_doc(session)
    utts, names, meta = doc["utterances"], doc["names"], doc["meta"]
    vocab = vocabulary(utts, names, meta, terms)
    fpath, lpath = off / "term_fixes.json", off / "session_log.jsonl"
    texts = hashlib.sha1(json.dumps([u["text"] for u in utts]).encode()).hexdigest()   # reruns after review edits
    fixes = json.load(open(fpath)) if fpath.exists() else None
    llm = None
    if (fixes is None or redo & {"fixes", "all"} or fixes.get("terms") != vocab or fixes.get("texts_in") != texts
            or fixes.get("aliases", {}) != parse_aliases(terms)):
        llm = LLM(url, resolve_model(url, model))
        print(f"name and game-term fixes ({llm.model}, {len(vocab)} names and terms) ...", flush=True)
        fixes = dict(term_fixes(utts, names, vocab, llm, parse_aliases(terms)), terms=vocab, model=llm.model,
                     texts_in=texts, aliases=parse_aliases(terms))
        json.dump(fixes, open(fpath, "w"), indent=1)
        redo = set(redo) | {"log"}
        real = [f for f in fixes["applied"] if not f["case"] and not f.get("alias")]
        print(f"  {len(real)} fixes (+{sum(f['case'] for f in fixes['applied'])} capitalisation, "
              f"{sum(bool(f.get('alias')) for f in fixes['applied'])} other spellings), "
              f"{len(fixes['rejected'])} rejected, {fixes['seconds']}s", flush=True)
        for f in real:
            print(f"    {fmt_t(f['t'])} {short_name(f['speaker'], names)}: {f['heard']!r} -> {f['new']!r}")
    if not lpath.exists() or redo & {"log", "all"}:
        llm = llm or LLM(url, resolve_model(url, model))
        turns = make_turns(utts, fixes["texts"])
        print(f"session log ({llm.model}): {len(utts)} utterances -> {len(turns)} turns ...", flush=True)
        entries, report = session_log(turns, names, llm)
        with open(lpath, "w") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")
        w = sum(r["words"] for r in report)
        json.dump(dict(model=llm.model, chunks=report), open(off / "session_log_report.json", "w"), indent=1)
        print(f"  {sum(r['kept'] * r['words'] for r in report) / max(1, w):.1%} of words kept, "
              f"{sum(r['s'] for r in report):.0f}s", flush=True)
    entries = [json.loads(l) for l in open(lpath)]
    ensure_review_audio(session)
    page = write_page(session, entries, fixes["applied"])
    print(f"{len(entries)} turns -> {page}")
    spath = off / "session_summary.md"
    if not spath.exists() or redo & {"log", "summary", "all"}:
        llm = llm or LLM(url, resolve_model(url, model))
        print(f"in-game transcript, summary and characters ({llm.model}) ...", flush=True)
        summarize(session, entries, names, llm, terms)
    print(f"-> {off / 'in_game.txt'}, {spath}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("session", help="session folder, e.g. recordings/2026-12-03-ufotw-real")
    ap.add_argument("--terms", help="more names and terms the fixes may use, comma-separated (NPCs, places); "
                                    "'Neve=Niamh=the fairy queen' marks one character's other names: one-word "
                                    "ones (Niamh) are replaced in the text, and the summary treats all as one")
    ap.add_argument("--url", default=LLM_URL, help=f"completions URL (default {LLM_URL})")
    ap.add_argument("--model", help="model id (default: the one the server has loaded)")
    ap.add_argument("--redo", default="", help="rerun cached steps: fixes, log, summary, or all")
    args = ap.parse_args(argv)
    session = Path(args.session)
    if not (session / "offline" / "words.jsonl").exists():
        sys.exit(f"no offline transcript in {session}: run  python -m gibson.offline {session}  first")
    run(session, args.url, args.model, args.terms, set(args.redo.split(",")) if args.redo else set())


if __name__ == "__main__":
    main()

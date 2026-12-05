"""Review and correct an offline transcript in the browser (after python -m gibson.offline).

    python -m gibson.review recordings/2026-12-03-ufotw-real [--port 8770]
    python -m gibson.review recordings/2026-12-03-ufotw-real --live-names "speaker_0=Andy,speaker_2=Rob"

Runs a small local web page (127.0.0.1 only) with the session audio and transcript. Words the alternate passes
heard differently are highlighted, with their readings one click away. Press ? on the page for the keys.

Edits are saved as you go to <session>/offline/review.json, and also written out as corrected.txt (names instead
of labels) and corrected.jsonl. The machine transcript is never changed, so the corrections can later be used as a
reference to score the passes against each other (python -m gibson.review SESSION --score).

--live-names: speaker names for the *live* transcript's labels (whoever you know spoke as speaker_N in the live
run). They're carried over to the offline labels where most of a label's words overlap one live label. Names you
set on the page are kept and win.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "static" / "review" / "review.html"


def fmt_t(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:04.1f}"


def read_jsonl(p):
    return [json.loads(l) for l in open(p)] if p.exists() else []


def ensure_review_audio(session):
    """A compressed, level-evened copy for listening: far-field table speech is quiet (about -36 dB) and uneven
    between seats, so dynaudnorm brings quiet speakers up. 100 Hz high-pass for the projector hum."""
    out = session / "offline" / "review.m4a"
    if not out.exists():
        print("making review audio (once; a minute or two for a long session) ...", flush=True)
        tmp = out.with_suffix(".tmp.m4a")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(session / "audio.flac"),
                        "-af", "highpass=f=100,dynaudnorm=f=250:g=15:m=30", "-ac", "1", "-c:a", "aac", "-b:a", "96k",
                        "-movflags", "+faststart", str(tmp)], check=True)
        tmp.rename(out)
    return out


def initial_names(off, live_names):
    """Offline speaker label -> name, from --live-names carried over by meta.json's speaker_map_live."""
    meta = json.load(open(off / "meta.json"))
    counts = meta.get("speakers") or {}
    cands = [(m.get("share", 0) * counts.get(spk, 0), spk, m["live"]) for spk, m in (meta.get("speaker_map_live") or {}).items()
             if m.get("live") in live_names and m.get("share", 0) >= 0.5]
    # one to one: when the offline diarizer splits a live label in two (it found a voice the live run merged),
    # only the label with the most overlapping words gets the name; the other is left for you to name
    names, used = {}, set()
    for _, spk, live in sorted(cands, reverse=True):
        if live not in used:
            names[spk] = live_names[live]; used.add(live)
    return names


def load_doc(session, live_names=None):
    off = session / "offline"
    words = read_jsonl(off / "words.jsonl")
    alts = read_jsonl(off / "alts.jsonl")
    meta = json.load(open(off / "meta.json"))
    review = json.load(open(off / "review.json")) if (off / "review.json").exists() else None
    if review:
        utts, names = review["utterances"], review.get("names", {})
    else:
        utts = []
        for u in read_jsonl(off / "transcript.jsonl"):
            utts.append(dict(id=str(u["id"]), start=u["start"], end=u["end"], speaker=u["speaker"], text=u["text"],
                             idx=list(range(u["w0"], u["w1"])), reviewed=False))
        names = {}
    for spk, name in initial_names(off, live_names or {}).items():
        names.setdefault(spk, name)
    return dict(session=session.name, meta=meta, names=names, utterances=utts,
                words=[[w["text"], w["spk"], w["start"], w["end"], w["d"]] for w in words],
                alts=[[a["i1"], a["i2"], a["src"], a["text"]] for a in alts])


def save_review(session, body):
    off = session / "offline"
    utts, names = body["utterances"], body.get("names", {})
    tmp = off / "review.json.tmp"
    json.dump(dict(names=names, utterances=utts), open(tmp, "w"))
    os.replace(tmp, off / "review.json")
    label = lambda s: names.get(s) or s or "?"
    with open(off / "corrected.txt.tmp", "w") as fh:
        for u in utts:
            if u["text"].strip():
                fh.write(f"[{fmt_t(u['start'])}] {label(u['speaker'])}: {u['text'].strip()}\n")
    os.replace(off / "corrected.txt.tmp", off / "corrected.txt")
    with open(off / "corrected.jsonl.tmp", "w") as fh:
        for u in utts:
            if u["text"].strip():
                fh.write(json.dumps(dict(start=u["start"], end=u["end"], speaker=u["speaker"], name=names.get(u["speaker"]),
                                         text=u["text"].strip(), reviewed=u.get("reviewed", False))) + "\n")
    os.replace(off / "corrected.jsonl.tmp", off / "corrected.jsonl")


def make_app(session, live_names):
    from fastapi import FastAPI, Request
    from fastapi.responses import FileResponse, JSONResponse

    app = FastAPI()
    lock = threading.Lock()
    audio = ensure_review_audio(session)

    @app.get("/")
    def page():
        return FileResponse(PAGE, headers={"Cache-Control": "no-store"})

    @app.get("/api/doc")
    def doc():
        return JSONResponse(load_doc(session, live_names))

    @app.post("/api/save")
    async def save(request: Request):
        body = json.loads(await request.body())
        with lock:
            save_review(session, body)
        return {"ok": True}

    @app.get("/audio")
    def audio_file():
        return FileResponse(audio, media_type="audio/mp4")

    return app


# --- scoring the passes against the corrections ------------------------------------------------------------------

def _toks(text):
    from .listen import norm
    return [norm(w) for w in text.split() if norm(w)]


def _errors(ref, hyp):
    e = 0
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, ref, hyp, autojunk=False).get_opcodes():
        if tag != "equal":
            e += max(i2 - i1, j2 - j1)
    return e


def score(session):
    """WER of the primary pass, each alternate and the live transcript, on the utterances marked reviewed.
    Alternates are read off their alignment to the primary words, so only words inside reviewed utterances count."""
    off = session / "offline"
    if not (off / "review.json").exists():
        sys.exit("no review.json yet: review some of the transcript first")
    review = json.load(open(off / "review.json"))
    words = read_jsonl(off / "words.jsonl")
    alts = read_jsonl(off / "alts.jsonl")
    done = [u for u in review["utterances"] if u.get("reviewed")]
    if not done:
        sys.exit("no utterances are marked reviewed yet")
    # the primary words the reviewed utterances came from (by original word index)
    cov = {i for u in done for i in u.get("idx", []) if i is not None}
    ref = _toks(" ".join(u["text"] for u in done))
    hyps = {"primary": [words[i]["text"] for i in sorted(cov)]}
    for s in sorted({a["src"] for a in alts}):
        # rebuild the alternate's word list from its differences to the primary; each of its words is tagged with
        # the primary word it stands for (an insertion counts with the word after it), so it can be cut to cov
        spans = {}
        for a in alts:
            if a["src"] == s:
                spans.setdefault(a["i1"], []).append(a)
        out, i = [], 0
        while i < len(words):
            skip_to = None
            for a in sorted(spans.get(i, []), key=lambda a: a["i2"] - a["i1"]):   # insertion before replacement
                out += [(i, w) for w in a["text"].split()]
                if a["i2"] > a["i1"]:
                    skip_to = a["i2"]
            if skip_to is not None:
                i = skip_to
                continue
            out.append((i, words[i]["text"]))
            i += 1
        hyps[s] = [w for k, w in out if k in cov]
    print(f"{len(done)} reviewed utterances, {len(ref)} reference words, {sum(u['end'] - u['start'] for u in done)/60:.1f} min")
    for name, h in hyps.items():
        e = _errors(ref, _toks(" ".join(h)))
        print(f"  {name:12} WER {100 * e / max(1, len(ref)):.1f}%")
    # speaker accuracy of the diarization, on reviewed utterances whose speaker you confirmed
    ok = sum(1 for u in done for i in u.get("idx", []) if i is not None and words[i]["spk"] == u["speaker"])
    tot = sum(1 for u in done for i in u.get("idx", []) if i is not None)
    if tot:
        print(f"  speaker labels agree with the reviewed speaker on {100 * ok / tot:.1f}% of words")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Review and correct an offline transcript.")
    ap.add_argument("session")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--live-names", default="", help="names for the live transcript's speaker labels, "
                                                     "e.g. 'speaker_0=Andy,speaker_2=Rob'")
    ap.add_argument("--score", action="store_true", help="score the passes against the reviewed utterances and exit")
    args = ap.parse_args(argv)
    session = Path(args.session)
    if not (session / "offline" / "words.jsonl").exists():
        sys.exit(f"no offline transcript in {session}: run  python -m gibson.offline {session}  first")
    if args.score:
        return score(session)
    live_names = dict(kv.split("=", 1) for kv in args.live_names.split(",") if "=" in kv)
    app = make_app(session, live_names)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"reviewing {session}  ->  {url}   (Ctrl-C to stop; edits are saved as you go)", flush=True)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

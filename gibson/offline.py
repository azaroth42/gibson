"""High-quality offline transcription of a recorded session. No server needed; run it after the game.

    python -m gibson.offline recordings/2026-12-03-ufotw-real
    python -m gibson.review recordings/2026-12-03-ufotw-real      # then correct what's left

Everything goes to <session>/offline/. Each model pass is cached there, so a rerun only does what's missing
(--redo NAME reruns one pass; --redo all reruns everything).

 1. audio.flac -> 16 kHz mono with a 100 Hz high-pass (the projector hum made the 30B invent words live).
 2. anchors: the streaming 0.6B model + Nemotron diarizer over the whole session, with the diarizer's "offline"
    preset (30 s lookahead; the live loop uses "low", 1 s). Gives a speaker and a time for every word heard.
    On the Hieron fan-transcript set the offline preset scored 97.6 vs 97.3% (autumn18) and 97.4 vs 97.4% (hieron11)
    speaker accuracy, and runs faster.
 3. words: Transcribe-30B BF16 (full precision) in ~2 min chunks cut at the quietest moment. On a 10 min stretch
    of the 2026-12-03 table audio, 10 min chunks (the corpus setting) dropped words and whole short commands that
    2 min chunks kept, and BF16 at 2 min was the variant closest to all the others.
 4. alternates: the same model with 45 s and 10 min chunks (different context, so different mistakes), plus the
    live transcript if there is one. On far-field table audio these disagree with each other on 15-20% of words,
    so where they differ is where the transcript most needs a human.
 5. the primary words get a speaker and time from the anchors; every alternate is aligned to the primary, giving
    for each word how many alternates disagree, what they heard instead, and words the primary may have missed.

Outputs (offline/): words.jsonl (one primary word per line: text, spk, start, end, d = alternates disagreeing),
alts.jsonl (alternate readings: primary words i1..i2 read as text; i1 == i2 means words the primary lacks before
word i1), transcript.jsonl / transcript.txt (utterances), meta.json, anchors.jsonl, passes/*.json (raw chunk text).

--log then runs gibson.session_log: a local LLM fixes misheard names and game terms (code-checked) and writes a
readable log tagged in-character / mechanics / table chatter (offline/session_log.html).
"""
import argparse
import gc
import json
import re
import subprocess
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
import soundfile as sf

from .listen import ANCHOR_MODEL, DIAR_MODEL, PROMPT, TERM_STOP, fmt_t, norm, project, strip_refusals

SR = 16000
MODELS = {"bf16": "nvidia/NVIDIA-Nemotron-3.5-Transcribe-30B-A4B",
          "nvfp4": "nvidia/NVIDIA-Nemotron-3.5-Transcribe-30B-A4B-NVFP4"}
UTT_GAP = 1.5      # a pause this long (s) starts a new utterance
UTT_MAX = 40.0     # split utterances longer than this at a sentence end, so they're easy to review


def log(*a):
    print(*a, flush=True)


def prepare_audio(session, out):
    wav = out / "audio_16k.wav"
    if not wav.exists():
        log("converting audio (16 kHz mono, 100 Hz high-pass) ...")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(session / "audio.flac"),
                        "-af", "highpass=f=100", "-ac", "1", "-ar", str(SR), str(wav)], check=True)
    audio, sr = sf.read(wav, dtype="float32")
    assert sr == SR
    return audio


def quiet_bounds(audio, target, lo_s=0, hi_s=None):
    """Chunks of about target seconds, each cut at the quietest 50 ms within +-target/4 of the mark."""
    hop = SR // 20
    seg = audio[int(lo_s * SR):int(hi_s * SR) if hi_s else len(audio)]
    n = len(seg) // hop
    rms = np.sqrt((seg[:n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-12)
    edges, t = [0], target
    while t < len(seg) / SR - target / 3:
        lo, hi = int((t - target / 4) * 20), int((t + target / 4) * 20)
        edges.append((lo + int(np.argmin(rms[lo:hi]))) * hop)
        t = edges[-1] / SR + target
    edges.append(len(seg))
    off = int(lo_s * SR)
    return [(s + off, e + off) for s, e in zip(edges[:-1], edges[1:])]


# --- anchors -----------------------------------------------------------------------------------------------------

def compute_anchors(audio, path):
    from mlx_audio.stt import load as load_stt
    from mlx_audio.vad import load as load_diar
    log("anchors: streaming 0.6B + Nemotron diarizer (offline preset) ...")
    t = time.perf_counter()
    stream_asr = load_stt(ANCHOR_MODEL)
    diar = load_diar(DIAR_MODEL, strict=True)
    diar.set_streaming_config("offline")
    toks = []
    for d in stream_asr.stream_generate_speakers(audio, diar, language="en-US"):
        toks += [(d.speaker, tk) for tk in d.tokens]
    toks.sort(key=lambda x: x[1].start)
    words = []
    for spk, tk in toks:
        if words and not tk.text.startswith(" ") and words[-1]["spk"] == spk:
            words[-1]["text"] += tk.text
            words[-1]["end"] = round(tk.end, 2)
        else:
            words.append(dict(text=tk.text.strip(), spk=spk, start=round(tk.start, 2), end=round(tk.end, 2)))
    words = [w for w in words if norm(w["text"])]
    with open(path, "w") as fh:
        for w in words:
            fh.write(json.dumps(w) + "\n")
    log(f"  {len(words)} anchor words, {len({w['spk'] for w in words})} speakers, {time.perf_counter() - t:.0f}s")
    del stream_asr, diar
    return words


# --- word passes -------------------------------------------------------------------------------------------------

class WordModel:
    """Loads a 30B checkpoint once and transcribes chunks with it."""

    def __init__(self, key):
        from mlx_audio.stt import load as load_stt
        log(f"loading {MODELS[key]} ...")
        self.key, self.model = key, load_stt(MODELS[key], strict=True)

    def run(self, clip, prompt, depth=0):
        r = self.model.generate(clip, prompt=prompt, speculative=True, num_draft_tokens=4,
                                max_tokens=int(len(clip) / SR * 10) + 40)
        if getattr(r, "finish_reason", None) == "length" and depth < 2 and len(clip) > 20 * SR:
            # runaway repetition: retry as two halves split at the quietest point near the middle
            mid = quiet_bounds(clip, len(clip) / SR / 2)[0][1]
            halves = [self.run(clip[:mid], prompt, depth + 1)[0], self.run(clip[mid:], prompt, depth + 1)[0]]
            return " ".join(t for t in halves if t), "split"
        return r.text.strip(), getattr(r, "finish_reason", None)

    def close(self):
        del self.model
        gc.collect()
        import mlx.core as mx
        mx.clear_cache()


def word_pass(wm, audio, chunk_s, prompt, anchors, partial=None):
    """partial: a file where finished chunks are kept as they're done, so a crashed pass resumes there."""
    t = time.perf_counter()
    chunks = []
    if partial and partial.exists():
        old = json.load(open(partial))
        if old.get("prompt") == prompt and old.get("chunk_s") == chunk_s:
            chunks = old["chunks"]
            log(f"    resuming after {len(chunks)} chunks")
    starts = np.array([a["start"] for a in anchors])
    bounds = quiet_bounds(audio, chunk_s)
    for k, (s, e) in enumerate(bounds):
        if k < len(chunks):
            continue
        if partial:
            json.dump(dict(prompt=prompt, chunk_s=chunk_s, chunks=chunks), open(partial, "w"))
        a0, a1 = s / SR, e / SR
        heard = int(((starts >= a0) & (starts < a1)).sum())
        if not heard:   # the streaming model heard nothing: skip, or the 30B may write out the term list
            chunks.append(dict(start=round(a0, 2), end=round(a1, 2), text="", finish="silent"))
            continue
        text, finish = wm.run(audio[s:e], prompt)
        text = " ".join(strip_refusals(text.split()))
        chunks.append(dict(start=round(a0, 2), end=round(a1, 2), text=text, finish=finish))
        if k % 10 == 9:
            log(f"    {k + 1}/{len(bounds)} chunks, {fmt_t(a1)} of audio, {time.perf_counter() - t:.0f}s")
    return dict(model=MODELS[wm.key], chunk_s=chunk_s, prompt=prompt, chunks=chunks,
                compute_s=round(time.perf_counter() - t, 1))


# --- alignment ---------------------------------------------------------------------------------------------------

def term_tokens(terms):
    toks = []
    for t in terms:
        tt = tuple(norm(x) for x in t.split() if norm(x))
        if tt and not (len(tt) == 1 and tt[0] in TERM_STOP):
            toks.append(tt)
    return sorted(set(toks), key=len, reverse=True)


def strip_term_echo(words, anchors, term_toks):
    """Drop runs of 3+ distinct context terms (the prompt's term list echoed into the transcript), unless the
    streaming model heard most of those terms there too: people do say "Doom and Vivian and Ernest and Sorcery"."""
    if len(term_toks) < 3:
        return words, 0
    h = [norm(w["text"]) for w in words]
    a_start = np.array([a["start"] for a in anchors]) if anchors else np.zeros(0)
    keep, i, dropped = [True] * len(words), 0, 0
    while i < len(h):
        j, seen = i, []
        while True:
            m = next((t for t in term_toks if tuple(h[j:j + len(t)]) == t and t not in seen), None)
            if m:
                j += len(m); seen.append(m)
            elif j < len(h) and h[j] in ("and", "or") and seen:
                j += 1
            else:
                break
        if len(seen) >= 3:
            lo, hi = words[i]["start"] - 3, words[j - 1]["end"] + 3
            near = [norm(anchors[k]["text"]) for k in np.nonzero((a_start >= lo) & (a_start <= hi))[0]]
            heard = sum(any(x == t[0] or SequenceMatcher(None, t[0], x).ratio() >= 0.75 for x in near) for t in seen)
            if heard * 2 < len(seen):
                keep[i:j] = [False] * (j - i)
                dropped += j - i
            i = j
        else:
            i += 1
    return [w for w, k in zip(words, keep) if k], dropped


def place_words(pass_, anchors):
    """Primary pass words with speaker and time from the anchors (aligned chunk by chunk)."""
    words = []
    for c in pass_["chunks"]:
        ws = [w for w in c["text"].split() if norm(w)]
        local = [a for a in anchors if c["start"] - 0.5 <= a["start"] < c["end"] + 0.5]
        for w, a in zip(ws, project(ws, local)):
            words.append(dict(text=w, spk=a["spk"] if a else None,
                              start=a["start"] if a else c["start"], end=a["end"] if a else c["start"]))
    # anchors can step back a little at chunk edges; keep times monotonic for playback and utterances
    for k in range(1, len(words)):
        if words[k]["start"] < words[k - 1]["start"]:
            words[k]["start"] = words[k - 1]["start"]
        words[k]["end"] = max(words[k]["end"], words[k]["start"])
    return words


def smooth_speakers(words, max_words=2, max_gap=0.5):
    """Give a run of <= max_words words the speaker of the runs on both sides when those match and the gaps are
    short: in crosstalk the diarizer flips speakers word by word, which leaves one-word lines. On the Hieron
    fan-transcript set this raised speaker accuracy slightly (97.6 -> 97.7, 97.4 -> 97.5); 3 words / 0.8 s and
    2 words / 1.5 s made it worse."""
    for _ in range(3):
        runs, i = [], 0
        while i < len(words):
            j = i
            while j < len(words) and words[j]["spk"] == words[i]["spk"]:
                j += 1
            runs.append((i, j)); i = j
        changed = 0
        for (a0, a1), (b0, b1), (c0, _) in zip(runs, runs[1:], runs[2:]):
            spk = words[a0]["spk"]
            if (b1 - b0 <= max_words and words[c0]["spk"] == spk and words[b0]["spk"] != spk
                    and words[b0]["start"] - words[a1 - 1]["end"] <= max_gap
                    and words[c0]["start"] - words[b1 - 1]["end"] <= max_gap):
                for x in range(b0, b1):
                    words[x]["spk"] = spk
                changed += 1
        if not changed:
            break
    return words


def align_alternate(primary, alt_words, src):
    """Where alt_words (plain strings) differ from the primary words: [{i1, i2, src, text}]."""
    a = [norm(w["text"]) for w in primary]
    b = [norm(w) for w in alt_words]
    out = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            out.append(dict(i1=i1, i2=i2, src=src, text=" ".join(alt_words[j1:j2])))
    return out


def utterances(words, gap=UTT_GAP, max_s=UTT_MAX):
    utts = []
    for i, w in enumerate(words):
        u = utts[-1] if utts else None
        new = (u is None or w["spk"] != u["speaker"] or w["start"] - u["end"] > gap
               or (w["start"] - u["start"] > max_s and re.search(r"[.?!]$", words[i - 1]["text"])))
        if new:
            utts.append(dict(start=w["start"], end=w["end"], speaker=w["spk"], w0=i, w1=i + 1))
        else:
            u["end"] = max(u["end"], w["end"]); u["w1"] = i + 1
    for u in utts:
        u["text"] = " ".join(w["text"] for w in words[u["w0"]:u["w1"]])
    return utts


def live_speaker_map(words, live_words):
    """For each offline speaker label, the live label most of its words overlap in time (and that share)."""
    if not live_words:
        return {}
    ls = np.array([w["start"] for w in live_words])
    votes = {}
    for w in words:
        k = int(np.searchsorted(ls, w["start"]))
        cands = [live_words[j] for j in (k - 1, k) if 0 <= j < len(live_words)]
        if cands:
            near = min(cands, key=lambda x: abs(x["start"] - w["start"]))
            if abs(near["start"] - w["start"]) < 1.0:
                votes.setdefault(w["spk"], {}).setdefault(near["spk"], 0)
                votes[w["spk"]][near["spk"]] += 1
    out = {}
    for spk, v in votes.items():
        best = max(v, key=v.get)
        out[spk] = dict(live=best, share=round(v[best] / sum(v.values()), 2))
    return out


# --- main --------------------------------------------------------------------------------------------------------

def load_terms(session, terms_file=None, extra=None):
    meta = json.load(open(session / "meta.json")) if (session / "meta.json").exists() else {}
    terms = list(meta.get("terms") or [])
    if terms_file:
        for line in open(terms_file):
            if not line.lstrip().startswith("#"):
                terms += [t.strip() for t in line.split(",")]
    if extra:
        terms += [t.strip() for t in extra.split(",")]
    seen, out = set(), []
    for t in terms:
        if t and t.lower() not in seen:
            seen.add(t.lower()); out.append(t)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("session", help="session folder, e.g. recordings/2026-12-03-ufotw-real")
    ap.add_argument("--model", choices=list(MODELS), default="bf16", help="30B checkpoint (default bf16)")
    ap.add_argument("--chunk", type=float, default=120, help="primary chunk length, seconds (default 120)")
    ap.add_argument("--alt-chunks", default="45,600",
                    help="chunk lengths for the alternate passes, comma-separated ('' for none; default 45,600)")
    ap.add_argument("--no-live", action="store_true", help="don't use the live transcript as an alternate")
    ap.add_argument("--terms-file", help="more context terms (names, places), one or more per line, comma-separated")
    ap.add_argument("--terms", help="more context terms, comma-separated")
    ap.add_argument("--redo", default="", help="rerun these cached steps: anchors, a pass name (e.g. bf16-120), or all")
    ap.add_argument("--log", action="store_true",
                    help="then make a readable session log with a local LLM (python -m gibson.session_log)")
    args = ap.parse_args(argv)

    session = Path(args.session)
    if not (session / "audio.flac").exists():
        sys.exit(f"no audio.flac in {session}")
    out = session / "offline"
    (out / "passes").mkdir(parents=True, exist_ok=True)
    redo = set(args.redo.split(",")) if args.redo else set()
    t0 = time.perf_counter()

    terms = load_terms(session, args.terms_file, args.terms)
    prompt = PROMPT.format(", ".join(terms))
    audio = prepare_audio(session, out)
    log(f"{session.name}: {len(audio) / SR / 3600:.2f} h of audio, {len(terms)} context terms")

    apath = out / "anchors.jsonl"
    if apath.exists() and not redo & {"anchors", "all"}:
        anchors = [json.loads(l) for l in open(apath)]
    else:
        anchors = compute_anchors(audio, apath)

    primary = f"{args.model}-{args.chunk:g}"
    alts = [f"{args.model}-{float(c):g}" for c in args.alt_chunks.split(",") if c.strip()]
    passes, wm = {}, None
    for name in [primary] + alts:
        p = out / "passes" / f"{name}.json"
        if p.exists() and not redo & {name, "all"}:
            passes[name] = json.load(open(p))
            if passes[name].get("prompt") == prompt:
                continue
            log(f"{name}: context terms changed since it was run; rerunning")
        wm = wm or WordModel(args.model)
        log(f"pass {name}: {float(name.split('-')[1]):g} s chunks ...")
        partial = p.with_suffix(".partial.json")
        if redo & {name, "all"}:
            partial.unlink(missing_ok=True)
        passes[name] = word_pass(wm, audio, float(name.split("-")[1]), prompt, anchors, partial)
        json.dump(passes[name], open(p, "w"), indent=1)
        partial.unlink(missing_ok=True)
        log(f"  {sum(len(c['text'].split()) for c in passes[name]['chunks'])} words, "
            f"{passes[name]['compute_s']:.0f}s")
    if wm:
        wm.close()

    words = place_words(passes[primary], anchors)
    words, echo = strip_term_echo(words, anchors, term_tokens(terms))
    words = smooth_speakers(words)
    alt_lists = {name: [w for c in passes[name]["chunks"] for w in c["text"].split() if norm(w)] for name in alts}
    live_words = []
    if not args.no_live and (session / "words.jsonl").exists():
        live_words = [json.loads(l) for l in open(session / "words.jsonl")]
        alt_lists["live"] = [w["text"] for w in live_words if norm(w["text"])]

    log("aligning alternates ...")
    alt_spans = []
    for src, aw in alt_lists.items():
        alt_spans += align_alternate(words, aw, src)
    alt_spans.sort(key=lambda s: (s["i1"], s["i2"], s["src"]))
    d = [0] * len(words)
    for s in alt_spans:
        for i in range(s["i1"], s["i2"]):
            d[i] += 1
    utts = utterances(words)

    with open(out / "words.jsonl", "w") as fh:
        for i, w in enumerate(words):
            fh.write(json.dumps(dict(i=i, text=w["text"], spk=w["spk"], start=round(w["start"], 2),
                                     end=round(w["end"], 2), d=d[i])) + "\n")
    with open(out / "alts.jsonl", "w") as fh:
        for s in alt_spans:
            fh.write(json.dumps(s) + "\n")
    with open(out / "transcript.jsonl", "w") as fh:
        for k, u in enumerate(utts):
            fh.write(json.dumps(dict(id=k, start=round(u["start"], 2), end=round(u["end"], 2), speaker=u["speaker"],
                                     w0=u["w0"], w1=u["w1"], text=u["text"])) + "\n")
    with open(out / "transcript.txt", "w") as fh:
        for u in utts:
            fh.write(f"[{fmt_t(u['start'])}] {u['speaker']}: {u['text']}\n")

    n_alt = len(alt_lists)
    agree = {k: sum(1 for x in d if x == k) for k in range(n_alt + 1)}
    speakers = {}
    for w in words:
        speakers[w["spk"]] = speakers.get(w["spk"], 0) + 1
    meta = dict(session=session.name, created=time.strftime("%Y-%m-%dT%H:%M:%S%z"), audio_s=round(len(audio) / SR, 1),
                models=dict(words=MODELS[args.model], anchors=ANCHOR_MODEL, diarization=f"{DIAR_MODEL} (offline preset)"),
                primary=primary, alternates=list(alt_lists), prompt=prompt, words=len(words), utterances=len(utts),
                echo_words_removed=echo, words_by_disagreeing_alternates=agree,
                speakers=dict(sorted(speakers.items(), key=lambda x: -x[1])),
                speaker_map_live=live_speaker_map(words, live_words),
                compute_s={k: v["compute_s"] for k, v in passes.items()}, total_s=round(time.perf_counter() - t0, 1))
    json.dump(meta, open(out / "meta.json", "w"), indent=1)
    log(f"\n{len(words)} words, {len(utts)} utterances, {len(speakers)} speakers -> {out}/")
    log("words where alternates disagree: " + ", ".join(f"{k} of {n_alt}: {v}" for k, v in agree.items()))
    log(f"review with:  python -m gibson.review {session}")
    if args.log:
        from . import session_log
        log("")
        session_log.run(session)
    else:
        log(f"readable log:  python -m gibson.session_log {session}")


if __name__ == "__main__":
    main()

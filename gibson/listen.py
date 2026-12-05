"""Live speaker-attributed transcription of the table, plus session recording.

Pipeline (one inference thread, Apple Silicon / MLX):
  - streaming Nemotron-3-Diarization + Nemotron-0.6B on every block -> speaker/time anchor words
  - every STEP s, NVIDIA Transcribe-30B over the last WINDOW s with the campaign's context terms
  - LocalAgreement-2: new words are committed once two consecutive passes agree on them; words about
    to leave the window are force-committed with their latest hypothesis
  - each committed 30B word takes speaker and time from the aligned anchor word (difflib)

Measured on podcast audio: ~9-11% WER vs human transcripts, ~97% speaker accuracy, words committed
p50 ~2.8 s / p90 ~4 s after they are spoken, ~30% GPU.

Session folder (recordings/<session>/): audio.flac (native rate, all channels), video.mkv (optional),
words.jsonl (every committed word), transcript.jsonl / transcript.txt (utterances), meta.json.

    python -m gibson.listen --session 2026-12-03-ufotw --terms-file rules/ufotw/terms.txt --video
    python -m gibson.listen --file some_episode.mp3 --start 600 --duration 300   # test on a recording
    python -m gibson.listen --list-devices

Voice commands: words after "Gibson" ("Gibson, give Vivian two Destiny") are posted to the app's
/ufotw/voice (--app, default http://localhost:8000), which has the local LLM interpret and apply them.
The app's active characters, their hold pools and playbooks, and the session terms entered on the GM panel
are added to the context terms, and re-read every 20 s (so an NPC added mid-session is used from then on).
"""
import argparse
import json
import re
import signal
import sys
import threading
import time
import traceback
from difflib import SequenceMatcher
from pathlib import Path

import os

import numpy as np

from .capture import ASR_SR, AudioCapture, FileSource, VideoCapture, list_devices, write_meta
from .wake import STOP_WORDS, Claims, CommandSender, FastSpotter, WakeSpotter, app_terms, claimed_send, is_wake

WORDS_MODEL = "nvidia/NVIDIA-Nemotron-3.5-Transcribe-30B-A4B-NVFP4"
# Smaller word models to compare against the 30B (--words-model); short names for the command line.
WORDS_MODELS = {"30b": WORDS_MODEL, "parakeet": "mlx-community/parakeet-tdt-0.6b-v2", "qwen3-asr": "Qwen/Qwen3-ASR-1.7B-hf"}
ANCHOR_MODEL = "mlx-community/nemotron-3.5-asr-streaming-0.6b"
DIAR_MODEL = "mlx-community/Nemotron-3-Diarization"
# NVIDIA's documented contextual prompt. Do NOT use mlx-audio's hotwords=, which leaks the term list
# into the transcript.
PROMPT = "Transcribe with punctuation and capitalization. Context terms: {}."
FEED_S = 0.16  # streaming feed granularity


def norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower().replace("’", "'"))


def project(words, anchors):
    """For each word, the aligned anchor (or the nearest preceding aligned one)."""
    if not anchors:
        return [None] * len(words)
    a = [norm(x["text"]) for x in anchors]
    b = [norm(w) for w in words]
    own = [None] * len(b)
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("equal", "replace") and i2 > i1:
            for k, j in enumerate(range(j1, j2)):
                own[j] = min(i1 + k * (i2 - i1) // (j2 - j1), len(a) - 1)
    for j in range(len(b)):
        if own[j] is None:
            own[j] = own[j - 1] if j else next((o for o in own if o is not None), 0)
    return [anchors[o] for o in own]


# On silence or noise the 30B model sometimes answers like a chat assistant ("I'm sorry, I cannot provide a
# transcription as there is no audio input received. Please provide the audio file ..."). Drop such sentences.
REFUSAL = re.compile(r"\b(provide (a|the) (transcription|audio file)|no (speech|audio) in the provided audio|no audio input"
                     r"|cannot (process|transcribe) audio|I am text-based|contains only background noise"
                     r"|audio (file|input) for transcription)", re.I)


def strip_refusals(hyp):
    out, sent = [], []
    for w in hyp:
        sent.append(w)
        if w[-1] in ".?!":
            if not REFUSAL.search(" ".join(sent)):
                out += sent
            sent = []
    if sent and not REFUSAL.search(" ".join(sent)):
        out += sent
    return out


def heard_nearby(word, k, anchors, radius=8):
    """Does a similar-sounding word appear among the streaming words around anchor index k?"""
    w = norm(word)
    near = [norm(a["text"]) for a in anchors[max(0, k - radius):k + radius + 1]]
    return w in "".join(near) or any(SequenceMatcher(None, w, x).ratio() >= 0.6 for x in near)


# Words from multi-word terms too common to police for prompt leaks ("I Know This", "Act Under Pressure").
TERM_STOP = set("""this that with have know what from they them there their about would could should
your youre into onto over under upon then than when where which while were been being does done
some just like only also even ever very much many more most other another every each here make
take give find tell call come back down away everything first i've""".split())


class LiveTranscriber:
    """Feed 16 kHz mono float32 blocks; committed words go to callbacks and the session folder.

    on_word(word) receives dicts {text, spk, start, end, delay}; on_utterance(utt) receives
    {start, end, speaker, text} when a speaker's turn ends (speaker change or `gap` s of silence).
    Times are seconds since the session started.
    """

    def set_terms(self, terms):
        """Replace the context terms (e.g. the GM added an NPC mid-session); the next pass uses them."""
        terms = list(terms)
        self._term_words = {w for t in terms for w in map(norm, t.split()) if len(w) >= 4 and w not in TERM_STOP}
        self._term_toks = sorted(([norm(x) for x in t.split() if norm(x)] for t in terms), key=len, reverse=True)
        self.terms = terms

    def __init__(self, terms=(), step=1.5, window=12.0, gap=1.5, speculative=True, suppress_term_words=False, out_dir=None,
                 on_word=None, on_utterance=None, clock=None, highpass=100.0, context=None, max_defer=3.0,
                 words_model=WORDS_MODEL, max_age=None, log=print):
        from mlx_audio.stt import load as load_stt
        from mlx_audio.vad import load as load_diar

        self.terms, self.step, self.window, self.gap = list(terms), step, window, gap
        # context: start each 30B pass this many seconds before the last committed word (None: always `window` s
        # back), so committed speech isn't decoded again every pass. max_defer: while captured audio is waiting,
        # postpone a pass (up to this many seconds) and read the waiting audio first, so passes run on the freshest
        # audio and a slow pass can't leave the loop further and further behind.
        self.context, self.max_defer = context, max_defer
        # max_age: commit a word once it is this many seconds old even if two passes haven't agreed on it yet
        # (None: only when it is about to leave the window, ~10 s on far-field audio where passes often disagree).
        self.max_age = max_age
        self._last_pass_wall = step
        self.speculative = speculative
        self.suppress_term_words = suppress_term_words
        self.on_word, self.on_utterance, self.log = on_word, on_utterance, log
        self.clock = clock  # callable -> perf_counter() time of session t=0 (for delay stats)
        self.out_dir = Path(out_dir) if out_dir else None
        # High-pass the audio the models hear (not the recording). On 2026-12-01 the projector added a 50-60 Hz
        # hum ~25 dB above the room's floor, nearly all of the noise; speech above 200 Hz was 20-40 dB clear of it.
        self._hp = self._hp_zi = None
        if highpass:
            from scipy.signal import butter, sosfilt_zi
            self._hp = butter(4, highpass, "highpass", fs=ASR_SR, output="sos")
            self._hp_zi = sosfilt_zi(self._hp) * 0.0

        log("loading models ...")
        t = time.perf_counter()
        self.words_model = WORDS_MODELS.get(words_model, words_model)
        self.final_asr = load_stt(self.words_model, strict=self.words_model == WORDS_MODEL)
        self._kind = type(self.final_asr).__module__.split(".")[-2]   # nemotron_transcribe, parakeet, qwen3_asr
        self.stream_asr = load_stt(ANCHOR_MODEL)
        self.diar = load_diar(DIAR_MODEL, strict=True)
        self.diar.set_streaming_config("low")
        self._words(np.zeros(ASR_SR * 4, np.float32), {})  # warm-up
        self.sess = self.stream_asr.create_speaker_streaming_session(self.diar, language="en-US")
        log(f"models ready in {time.perf_counter() - t:.0f}s")

        keep = int((window + 10) * ASR_SR)
        self._buf = np.zeros(0, np.float32)   # recent audio
        self._buf_start = 0                   # session sample index of _buf[0]
        self._keep = keep
        self._feed_rem = np.zeros(0, np.float32)
        self.samples = 0                      # session samples received
        self._toks = []                       # streaming (speaker, token), pruned to the recent window
        self._committed = []                  # recent committed words (alignment tail)
        self._pending = []
        self._next_pass = step
        self._utt = None
        self.stats = dict(passes=0, skipped=0, runaway=0, pass_s=0.0, words=0, forced=0, echo_words=0, delays=[])
        self.set_terms(self.terms)
        if self.out_dir:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            self._words_fh = open(self.out_dir / "words.jsonl", "a")
            self._utt_fh = open(self.out_dir / "transcript.jsonl", "a")
            self._txt_fh = open(self.out_dir / "transcript.txt", "a")
            self._pass_fh = open(self.out_dir / "passes.jsonl", "a")

    @property
    def now(self):
        return self.samples / ASR_SR

    # ---- audio in ----
    def feed(self, block, behind_s=0.0):
        """Add audio. `behind_s`: captured audio still waiting to be fed (s); a pass waits for it."""
        block = np.asarray(block, np.float32)
        if self._hp is not None and len(block):
            from scipy.signal import sosfilt
            block, self._hp_zi = sosfilt(self._hp, block, zi=self._hp_zi)
            block = block.astype(np.float32)
        self._buf = np.concatenate([self._buf, block])
        if len(self._buf) > 2 * self._keep:
            drop = len(self._buf) - self._keep
            self._buf, self._buf_start = self._buf[drop:], self._buf_start + drop
        self.samples += len(block)

        x = np.concatenate([self._feed_rem, block])
        n = int(FEED_S * ASR_SR)
        while len(x) >= n:
            self._add_tokens(self.sess.feed(x[:n])); x = x[n:]
        self._feed_rem = x

        if self.now >= self._next_pass:
            if behind_s > 0.25 and self.now < self._next_pass + self.max_defer:
                return   # newer audio is already waiting: read it first
            t = time.perf_counter()
            self._pass(final=False)
            self._last_pass_wall = time.perf_counter() - t
            self._next_pass = self.now + self.step

    def finish(self):
        """Flush: final streaming tokens, a last 30B pass that commits everything, close the turn."""
        if len(self._feed_rem):
            self._add_tokens(self.sess.feed(self._feed_rem))
        self._add_tokens(self.sess.feed([], final=True))
        if self.samples:
            self._pass(final=True)
        self._close_utterance()
        if self.out_dir:
            for fh in (self._words_fh, self._utt_fh, self._txt_fh, self._pass_fh):
                fh.close()

    def _add_tokens(self, deltas):
        self._toks += [(d.speaker, t) for d in deltas for t in d.tokens]

    def _anchor_words(self, since):
        """Streaming tokens -> words {text, spk, start, end}. Tokens from different speakers arrive out of
        time order, so sort before joining subword pieces."""
        out = []
        for spk, t in sorted((x for x in self._toks if x[1].end >= since), key=lambda x: x[1].start):
            if out and not t.text.startswith(" ") and out[-1]["spk"] == spk:
                out[-1]["text"] += t.text; out[-1]["end"] = t.end
            else:
                out.append(dict(text=t.text.strip(), spk=spk, start=t.start, end=t.end))
        return [w for w in out if norm(w["text"])]

    def stream_words(self, since):
        """The streaming model's words {text, spk, start, end} that end after `since` (rough, but ~2 s behind)."""
        return self._anchor_words(since)

    def command_text(self, t0, t1):
        """The 30B's words for a voice command spoken from t0 ("Gibson") to t1: the words after the wake word, up to
        "done". None if the 30B doesn't hear the wake word (then it is probably not a command)."""
        # From 1 s before "Gibson" (the streaming model's word times can be ~0.5 s off), and at least 3 s long: very
        # short clips make the model echo the prompt. Words before the wake word are dropped below.
        start = min(t0 - 1.0, t1 + 0.5 - 3.0)
        a = max(0, int(start * ASR_SR) - self._buf_start)
        b = max(0, int((t1 + 0.5) * ASR_SR) - self._buf_start)
        clip = self._buf[a:b]
        kw = dict(max_tokens=int(len(clip) / ASR_SR * 10) + 40)
        if self.terms:
            kw["prompt"] = PROMPT.format(", ".join(self.terms))
        out = self._words(clip, kw)
        hyp = self._strip_term_echo(strip_refusals([w for w in out.text.split() if norm(w)]))
        wakes = [i for i, w in enumerate(hyp) if is_wake(w)]
        if not wakes:
            return None
        cmd = []
        for w in hyp[wakes[-1] + 1:]:
            if norm(w).removesuffix("'s") in STOP_WORDS:
                break
            cmd.append(w)
        return " ".join(cmd).strip(" ,.;:!?-")

    def heard_after(self, t):
        """Start time of the first word the streaming model heard after time t, or None (nobody talking)."""
        later = [x[1].start for x in self._toks if x[1].start > t and x[1].text.strip()]
        return min(later) if later else None

    # ---- 30B pass + LocalAgreement ----
    def _pass(self, final):
        now = self.now
        ws = max(0.0, now - self.window)
        if self.context is not None and self._committed:
            ws = max(ws, min(self._committed[-1]["end"] - self.context, now - self.context))
        if len(self._toks) > 2000:
            self._toks = [x for x in self._toks if x[1].end >= ws - 10]
        anchors = [a for a in self._anchor_words(ws - 2) if a["end"] >= ws - 0.3]
        if not anchors:
            # No speech heard by the streaming model: on silence/room noise the 30B model invents text
            # (typically the context-term list), so don't run it.
            self.stats["skipped"] += 1
            self._pending = []
            return
        s0 = int(ws * ASR_SR) - self._buf_start
        clip = self._buf[max(0, s0):]
        kw = dict(prompt=PROMPT.format(", ".join(self.terms))) if self.terms and now - ws >= 2.5 else {}
        # Cap the output: fast speech is ~5 tokens/s. Without a cap a degenerate pass ("some, some, some, ...")
        # ran to the 16k-token default for ~2 minutes on 2026-12-01 and left the loop 140 s behind live.
        kw["max_tokens"] = int(self.window * 10) + 40
        t = time.perf_counter()
        out = self._words(clip, kw)
        self.stats["passes"] += 1; self.stats["pass_s"] += time.perf_counter() - t
        if self.out_dir:
            self._pass_fh.write(json.dumps(dict(t=round(now, 2), clip_s=round(len(clip) / ASR_SR, 2),
                                                ms=round(1000 * (time.perf_counter() - t)), words=len(out.text.split()))) + "\n")
        if getattr(out, "finish_reason", None) == "length":
            # Runaway repetition: ignore this pass; the next one covers the same audio.
            self.stats["runaway"] += 1
            self.log(f"\n  (ignored a runaway 30B pass: {' '.join(out.text.split()[:8])} ...)")
            return
        hyp = strip_refusals([w for w in out.text.split() if norm(w)])
        hyp = self._strip_term_echo(hyp)
        own = project(hyp, anchors)
        # Optional (off by default): drop a context-term word with nothing similar among the nearby streaming
        # words. Measured 2026-11-29 on ~13 min of far-field table audio it removed ~11 real words (Doom, contact,
        # Grifter, advantage, ...) for 1 prompt-induced one, so accuracy is better without it. Silence is handled
        # by skipping passes with no streaming words, and echoed term lists by _strip_term_echo.
        # A context-term word with nothing similar among the nearby streaming words is most likely the
        # prompt leaking (seen on quiet far-field audio) or a prompt-induced substitution. Such words stay
        # in the hypothesis (so pass-to-pass agreement isn't disturbed) but are not emitted when committed.
        # Words from the last 1.5 s get the benefit of the doubt: the streaming model lags behind.
        index = {id(x): i for i, x in enumerate(anchors)}
        suspect = [self.suppress_term_words and norm(w) in self._term_words and (final or now - own[j]["end"] > 1.5)
                   and not heard_nearby(w, index[id(own[j])], anchors) for j, w in enumerate(hyp)]

        # where the already-committed text ends inside this hypothesis
        tail = [c for c in self._committed if c["end"] >= ws - 0.3]
        k = 0
        if tail:
            sm = SequenceMatcher(None, [norm(c["text"]) for c in tail], [norm(h) for h in hyp], autojunk=False)
            blocks = [b for b in sm.get_matching_blocks() if b.size]
            if blocks:
                last = blocks[-1]
                k = min(len(hyp), last.b + last.size + (len(tail) - (last.a + last.size)))
        new, new_own, new_suspect = hyp[k:], own[k:], suspect[k:]

        if final:
            n = len(new)
        else:
            n = 0
            while n < min(len(new), len(self._pending)) and norm(new[n]) == norm(self._pending[n]):
                n += 1
            # leaves the window before the next pass
            horizon = (now + max(self.step, self._last_pass_wall)) - self.window + 1.0
            if self.max_age is not None:
                horizon = max(horizon, now - self.max_age)
            force = n
            for j in range(n, len(new)):
                if new_own[j] is not None and new_own[j]["end"] < horizon:
                    force = j + 1
            self.stats["forced"] += force - n
            n = force
        for w, o, bad in zip(new[:n], new_own[:n], new_suspect[:n]):
            self._commit(w, o, now, suppress=bad)
        self._pending = new[n:]
        if len(self._committed) > 600:
            self._committed = self._committed[-300:]

    def _words(self, clip, kw):
        """Run the word model on a clip. kw: prompt (context terms) and max_tokens, as the 30B takes them."""
        if self._kind == "parakeet":   # no prompt, no token cap
            import mlx.core as mx
            return self.final_asr.generate(mx.array(clip))
        if self._kind == "qwen3_asr":   # context terms go in the system prompt
            sp = kw["prompt"].split("Context terms: ", 1)[1] if "prompt" in kw else None
            return self.final_asr.generate(clip, language="English", system_prompt=sp, max_tokens=kw.get("max_tokens", 8192))
        if self.speculative:
            kw = dict(kw, speculative=True, num_draft_tokens=4)
        return self.final_asr.generate(clip, **kw)

    def _strip_term_echo(self, hyp):
        """Drop runs of 3+ distinct context terms back to back (the prompt echoed into the transcript)."""
        if len(self._term_toks) < 3:
            return hyp
        h = [norm(w) for w in hyp]
        keep, i = [True] * len(hyp), 0
        while i < len(h):
            j, seen = i, []
            while True:
                m = next((t for t in self._term_toks if h[j:j + len(t)] == t and t not in seen), None)
                if m:
                    j += len(m); seen.append(m)
                elif j < len(h) and h[j] in ("and", "or") and seen:
                    j += 1
                else:
                    break
            if len(seen) >= 3:
                keep[i:j] = [False] * (j - i)
                self.stats["echo_words"] += j - i
                i = j
            else:
                i += 1
        return [w for w, k in zip(hyp, keep) if k]

    def _commit(self, text, anchor, now, suppress=False):
        prev = self._committed[-1] if self._committed else None
        if anchor:
            spk, start, end = anchor["spk"], anchor["start"], anchor["end"]
        else:
            spk = prev["spk"] if prev else None
            start = end = prev["end"] if prev else now
        delay = (time.perf_counter() - self.clock()) - end if self.clock and self.clock() else None
        w = dict(text=text, spk=spk, start=round(start, 2), end=round(end, 2),
                 delay=round(delay, 2) if delay is not None else None, lag=round(now - end, 2))   # lag: in audio time
        self._committed.append(w)  # kept for alignment even when suppressed
        if suppress:
            self.stats["echo_words"] += 1
            return
        self.stats["words"] += 1
        if delay is not None and anchor:
            self.stats["delays"].append(delay)
        if self.out_dir:
            self._words_fh.write(json.dumps(w) + "\n"); self._words_fh.flush()
        if self.on_word:
            self.on_word(w)
        u = self._utt
        if u and u["speaker"] == spk and start - u["end"] <= self.gap:
            u["text"] += " " + text; u["end"] = max(u["end"], end)
        else:
            self._close_utterance()
            self._utt = dict(start=start, end=end, speaker=spk, text=text)

    def _close_utterance(self):
        u, self._utt = self._utt, None
        if not u:
            return
        if self.out_dir:
            self._utt_fh.write(json.dumps(u) + "\n"); self._utt_fh.flush()
            self._txt_fh.write(f"[{fmt_t(u['start'])}] {u['speaker']}: {u['text']}\n"); self._txt_fh.flush()
        if self.on_utterance:
            self.on_utterance(u)

    def summary(self):
        s, d = self.stats, np.array(self.stats["delays"])
        out = dict(audio_s=round(self.now, 1), words=s["words"], forced_words=s["forced"], passes=s["passes"],
                   skipped_silent=s["skipped"], runaway_passes=s["runaway"], echo_words_removed=s["echo_words"],
                   mean_pass_ms=round(1000 * s["pass_s"] / max(1, s["passes"])),
                   gpu_duty=round(s["pass_s"] / max(self.now, 1e-9), 3))
        if len(d):
            out.update(delay_p50=round(float(np.median(d)), 2), delay_p90=round(float(np.percentile(d, 90)), 2),
                       delay_max=round(float(d.max()), 2), over_5s=round(float(np.mean(d > 5)), 3))
        return out


def fmt_t(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:04.1f}"


def load_terms(args, first=()):
    terms = list(first)
    if args.terms_file:
        for line in open(args.terms_file):
            if not line.lstrip().startswith("#"):
                terms += [t.strip() for t in line.split(",")]
    if args.terms:
        terms += [t.strip() for t in args.terms.split(",")]
    seen, out = set(), []
    for t in terms:
        if t and t.lower() not in seen:
            seen.add(t.lower()); out.append(t)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--session", help="session name (default: date-time)")
    ap.add_argument("--out", default="recordings", help="parent folder for session folders")
    ap.add_argument("--mic", default="Angetube", help="audio input (name substring)")
    ap.add_argument("--rate", type=int, help="capture sample rate (default: device default)")
    ap.add_argument("--video", action="store_true", help="also record the camera")
    ap.add_argument("--camera", default="Angetube", help="camera (name substring)")
    ap.add_argument("--video-size", default="1920x1080")
    ap.add_argument("--no-asr", action="store_true", help="record only")
    ap.add_argument("--terms", help="comma-separated context terms (names, places, moves)")
    ap.add_argument("--terms-file", help="file of context terms, comma or newline separated")
    ap.add_argument("--step", type=float, default=1.5)
    ap.add_argument("--window", type=float, default=12.0)
    ap.add_argument("--words-model", default="30b", help="word model: 30b, parakeet, qwen3-asr or a Hugging Face id")
    ap.add_argument("--context", type=float, help="start each pass this many s before the last committed word "
                    "(default: always --window s back)")
    ap.add_argument("--max-age", type=float, help="commit a word once it is this many s old, agreed or not")
    ap.add_argument("--max-defer", type=float, default=3.0, help="postpone a pass up to this long to read waiting audio first")
    ap.add_argument("--highpass", type=float, default=100.0,
                    help="cut hum and rumble below this many Hz before transcribing (0 = off; the recording is unfiltered)")
    ap.add_argument("--file", help="transcribe an audio file at real-time pace instead of the mic")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--duration", type=float)
    ap.add_argument("--fast", action="store_true", help="with --file: don't pace to real time")
    ap.add_argument("--app", default=os.getenv("GIBSON_APP", "http://localhost:8000"),
                    help="GIBSON web app that applies voice commands (env GIBSON_APP)")
    ap.add_argument("--no-commands", action="store_true", help="don't listen for 'Gibson, ...' commands")
    ap.add_argument("--no-fast-commands", action="store_true",
                    help="only spot commands in the committed transcript (slower), not in the streaming words")
    ap.add_argument("--require-done", action="store_true",
                    help="a command ends only when the speaker says 'done' (or after ~6 s of silence), never at a short pause")
    ap.add_argument("--parent-pid", type=int, help=argparse.SUPPRESS)   # set by main.py --listen
    ap.add_argument("--dry-run-commands", action="store_true",
                    help="send commands to the app but don't change anything (the app reports what it would do)")
    args = ap.parse_args(argv)

    if args.list_devices:
        print(list_devices()); return

    name = args.session or time.strftime("%Y-%m-%d-%H%M")
    session = Path(args.out) / name
    if session.exists() and any(session.iterdir()) and not args.file:
        sys.exit(f"{session} already exists; choose another --session")
    session.mkdir(parents=True, exist_ok=True)
    commands = not args.no_commands and not args.no_asr
    first = []
    if commands:
        for attempt in range(20):   # when main.py starts us, the server may still be starting
            try:
                first = app_terms(args.app)
                print(f"voice commands -> {args.app}  (terms from the app: {', '.join(first)})", flush=True)
                break
            except Exception as e:
                if attempt == 19:
                    print(f"warning: can't reach the app at {args.app} ({e}); commands will be sent there anyway",
                          flush=True)
                    first = ["Gibson"]
                else:
                    time.sleep(1)
    terms = load_terms(args, first)

    if args.file:
        src = FileSource(args.file, start=args.start, duration=args.duration, realtime=not args.fast)
        video = None
    else:
        src = AudioCapture(args.mic, session_dir=session, samplerate=args.rate)
        video = VideoCapture(args.camera, session_dir=session, size=args.video_size) if args.video else None

    # Recording starts before the models load; the transcriber catches up on the backlog.
    src.start()
    if video:
        video.start()
    print(f"recording to {session}/  ({src.device_name}, {src.samplerate} Hz, {src.channels} ch"
          f"{', video ' + video.camera if video else ''})  Ctrl-C to stop", flush=True)
    write_meta(session, session=name, terms=terms, audio=src.meta(), video=video.meta() if video else None)

    tr, stop = None, threading.Event()
    say = lambda m: print(m, flush=True)
    sender = CommandSender(args.app, dry_run=args.dry_run_commands, session=name, log=say) if commands else None
    claims = Claims()
    spotter = (WakeSpotter(claimed_send(sender.send, claims, say), require_done=args.require_done, log=say)
               if commands else None)
    fast = None

    def on_sigint(*_):  # first Ctrl-C: stop cleanly after the current step; second: abort
        print("\n  stopping ...", flush=True)
        stop.set()
        signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGINT, on_sigint)

    if args.parent_pid:
        # Started by main.py --listen: stop (cleanly) if the server goes away without stopping us, e.g. after a
        # second Ctrl-C or a closed terminal. An orphaned listener would keep sending every command a second time.
        def watch_parent():
            while not stop.wait(2):
                if os.getppid() != args.parent_pid:
                    print("\n  the server has gone; stopping ...", flush=True)
                    stop.set()
        threading.Thread(target=watch_parent, daemon=True).start()

    try:
        if not args.no_asr:
            cur = [None]

            def show(w):
                if w["spk"] != cur[0]:
                    cur[0] = w["spk"]
                    print(f"\n[{fmt_t(w['start'])}] {w['spk']}:", end="")
                print(" " + w["text"], end="", flush=True)
                if spotter:
                    spotter.word(w)

            tr = LiveTranscriber(terms, step=args.step, window=args.window, out_dir=session, on_word=show,
                                 clock=lambda: src.t0, highpass=args.highpass, context=args.context,
                                 max_defer=args.max_defer, words_model=args.words_model,
                                 max_age=args.max_age)
            if commands:
                # pick up terms changed while we run: session terms the GM adds on the GM panel, characters made
                # active, an edited --terms-file. meta.json keeps every term used, for the offline pass.
                def refresh_terms():
                    used = list(terms)
                    while not stop.wait(20):
                        try:
                            new = load_terms(args, app_terms(args.app))
                        except Exception:
                            continue
                        if new != tr.terms:
                            added = [t for t in new if t not in tr.terms]
                            removed = [t for t in tr.terms if t not in new]
                            tr.set_terms(new)
                            say("\n  (context terms" + (": + " + ", ".join(added) if added else "")
                                + (" − " + ", ".join(removed) if removed else "") + ")")
                            used += [t for t in new if t not in used]
                            write_meta(session, terms=used)
                threading.Thread(target=refresh_terms, daemon=True).start()
            if commands and not args.no_fast_commands:
                fast = FastSpotter(tr, claimed_send(sender.send, claims, say), require_done=args.require_done, log=say)
            last_note = time.time()
            for block in src.blocks():
                if stop.is_set():
                    break
                tr.feed(block, src.backlog_s())
                if fast:
                    fast.tick()
                if spotter:
                    spotter.tick(tr.now, tr.heard_after)
                if time.time() - last_note > 30 and src.backlog_s() > 5:
                    print(f"\n  (catching up: {src.backlog_s():.0f}s behind live)", flush=True)
                    last_note = time.time()
        elif not args.file:
            while not stop.wait(0.5):
                pass
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        if not args.file:
            print("\nTranscription failed; the recording continues. Ctrl-C to stop.", flush=True)
            while not stop.wait(0.5):
                pass
    finally:
        src.stop()
        if video:
            video.stop()
        meta = dict(audio=src.meta(), video=video.meta() if video else None)
        if tr:
            try:
                if isinstance(src, AudioCapture):
                    for block in src.blocks():  # anything captured but not yet consumed
                        tr.feed(block)
                tr.finish()
                if spotter:
                    spotter.finish()
            except Exception:
                traceback.print_exc()
            meta["asr"] = dict(models=dict(words=tr.words_model, anchors=ANCHOR_MODEL, diarization=DIAR_MODEL + " (low)"),
                               prompt=PROMPT, step=args.step, window=args.window, **tr.summary())
            print("\n\n" + json.dumps(meta["asr"], indent=1))
        write_meta(session, **meta)
        if sender:
            sender.close()
        print(f"\nsaved {session}/")


if __name__ == "__main__":
    main()

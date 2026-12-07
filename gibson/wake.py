"""Spot "Gibson, <command>" in the live transcript and hand the command to the app.

Two spotters, so a command is acted on quickly but never lost:
- FastSpotter watches the fast streaming model's words (~2 s behind speech). When it hears "Gibson ... done" (or a
  pause), it has the 30B model transcribe just that stretch of audio and sends the result straight away, about a
  second after the command ends, however far behind the committed transcript is.
- WakeSpotter watches the committed 30B words. The streaming model sometimes misses "Gibson", so this one catches
  those commands, later. Both claim a command by the time of its wake word (Claims), so it is sent only once.

WakeSpotter watches committed words (LiveTranscriber.on_word) and decides when a command has ended:
a pause of `end_gap` s in the audio after its last word. Whether anyone is still talking comes from the
fast streaming model (heard_after), not from the 30B model's uncommitted words, which on quiet audio are
often invented text that would hold a command back for seconds. CommandSender posts commands to POST /ufotw/voice from a background
thread, so the ASR loop never waits on the LLM.
"""
import queue
import re
import threading
import time
from difflib import SequenceMatcher

import httpx

# How the speech models have written (or might write) the wake word.
WAKE_WORDS = {"gibson", "gibsons", "gipson", "gibbson", "gibsen", "gibsun", "gibsonn"}
# Saying "done" ends a command at once ("Gibson, add one Destiny to Vivian, done"), without waiting for a pause.
STOP_WORDS = {"done", "dun"}


def norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower().replace("’", "'")).removesuffix("'s")


class WakeSpotter:
    """Feed committed words with word(); call tick() after each audio block. on_command(text, speaker, t)
    gets the words after the wake word.

    end_gap:   silence (audio seconds) after the last command word that ends the command
    max_wait:  give up (wake word alone) or fire anyway (words) when nothing new arrives for this long,
               even if the transcriber still holds uncommitted words
    """

    def __init__(self, on_command, end_gap=1.6, short_gap=3.0, stream_lag=2.0, max_wait=8.0, no_words_wait=10.0,
                 max_words=30, require_done=False, log=print):
        self.on_command, self.end_gap, self.max_wait = on_command, end_gap, max_wait
        # A command needs at least who, how many and what ("add one Doom"), so a pause after fewer than 3 words
        # is more likely the speaker thinking ("Gibson, give Clem ... one Intel") than the end.
        self.short_gap = short_gap
        if require_done:   # only "done" (or a long silence) ends a command, so pauses mid-command are safe
            self.end_gap = self.short_gap = max_wait - 2.0
        self.stream_lag = stream_lag   # the streaming model reports a word up to ~1.85 s after it ends (measured)
        self.no_words_wait, self.max_words, self.log = no_words_wait, max_words, log
        self.words = None   # None = not listening for a command; list = collecting
        self.now = 0.0
        self.fired_end = -1.0   # end time of the last command sent (to drop re-committed duplicates)
        self.speaker = None
        self.last_end = 0.0
        self.wake_t = 0.0

    def word(self, w):
        t = norm(w["text"])
        if t in WAKE_WORDS:
            self._fire()
            self.words, self.speaker, self.last_end, self.wake_t = [], w["spk"], w["end"], w["start"]
            return
        if self.words is None:
            return
        if t in STOP_WORDS:
            self.last_end = max(self.last_end, w["end"])
            self._fire()
            return
        if self.words and w["start"] - self.last_end > self._gap():
            self._fire()   # a pause ended the command; this word is someone carrying on talking
            return
        self.words.append(w["text"])
        self.last_end = max(self.last_end, w["end"])
        if len(self.words) >= self.max_words:
            self._fire()

    def tick(self, now, heard_after=None):
        """now: audio time (s). heard_after(t): when the streaming model next heard speech after t, or None.

        Fire when the command's last word is followed by end_gap s of silence, or by a pause of end_gap
        before someone else talks. If speech follows straight on, wait for those words to be committed (they
        may finish the command), but no longer than max_wait.
        """
        self.now = now
        if self.words is None:
            return
        quiet = now - self.last_end
        nxt = heard_after(self.last_end + 0.05) if heard_after else None
        if nxt is not None:
            paused = nxt - self.last_end > self._gap()   # someone spoke again, after a pause or straight on
        else:   # nothing heard yet: silence only counts once the streaming model has had time to report speech
            paused = now - self.stream_lag >= self.last_end + self._gap()
        if not self.words:
            if quiet >= self.no_words_wait and (paused or quiet >= self.no_words_wait + 5):
                self.log("  (wake word, but no command followed)")
                self.words = None
        elif quiet >= self._gap() and (paused or quiet >= self.max_wait):
            self._fire()

    def _gap(self):
        return self.end_gap if len(self.words or ()) >= 3 else self.short_gap

    def finish(self):
        self._fire()

    def _fire(self):
        words, self.words = self.words, None
        if words:
            text = " ".join(words).strip(" ,.;:!?-")
            if self.last_end <= self.fired_end:
                # Its words carry the times of an earlier command: the transcriber re-committed the same
                # speech (seen live: "Gibson. Add one doom." twice, same timestamps), or invented text after it.
                self.log(f"\n  (dropped a repeat of the previous command: {text!r})")
                return
            self.fired_end = self.last_end
            if text:
                self.log(f"\n  (command ended at {self.last_end:.1f}s, fired at {self.now:.1f}s audio time)")
                self.on_command(text, self.speaker, self.wake_t)


class Claims:
    """Wake-word times of commands already sent, so the two spotters don't send the same command twice."""

    def __init__(self, tol=2.0):
        self.tol, self.times = tol, []

    def claim(self, t):
        """True (and remembered) if no command near time t was sent yet."""
        if t is not None and any(abs(t - x) <= self.tol for x in self.times):
            return False
        if t is not None:
            self.times = self.times[-50:] + [t]
        return True


def claimed_send(send, claims, log=print):
    """Wrap a send(text, speaker, t) so a command whose wake word was already handled is dropped."""
    def go(text, speaker=None, t=None):
        if claims.claim(t):
            send(text, speaker, t)
        else:
            log(f"\n  (already sent: {text!r})")
    return go


def is_wake(w):
    return norm(w) in WAKE_WORDS


def sounds_like_wake(w):
    """Looser than is_wake, for the streaming model's rough words ("Gimpson", seen 2026-12-01). A false match only
    costs one 30B pass: the fast spotter sends nothing unless the 30B also hears "Gibson"."""
    n = norm(w)
    return n in WAKE_WORDS or (5 <= len(n) <= 9 and SequenceMatcher(None, n, "gibson").ratio() >= 0.7)


# The streaming model also writes "done" as "Don" (seen 2026-12-01).
FAST_STOP_WORDS = STOP_WORDS | {"don"}


class FastSpotter:
    """Spot "Gibson ... done" in the streaming model's words and send the 30B's reading of that audio at once.

    tr: the LiveTranscriber (stream_words(since), now, command_text(t0, t1)). Call tick() after each audio block.
    Gaps as in WakeSpotter; times are audio seconds. The streaming model reports a word up to ~2 s late, so
    silence only counts after stream_lag.
    """

    def __init__(self, tr, send, end_gap=1.6, short_gap=3.0, stream_lag=2.0, max_wait=8.0, max_words=30,
                 require_done=False, log=print):
        self.tr, self.send, self.log, self.max_words = tr, send, log, max_words
        self.end_gap, self.short_gap, self.stream_lag, self.max_wait = end_gap, short_gap, stream_lag, max_wait
        if require_done:
            self.end_gap = self.short_gap = max_wait - 2.0
        self.wake = None        # the streaming word "Gibson" of the command being collected
        self.handled = -1.0     # audio time up to which commands are dealt with

    def tick(self):
        now = self.tr.now
        words = [w for w in self.tr.stream_words(max(self.handled, now - 30)) if w["start"] > self.handled]
        if self.wake is None:
            self.wake = next((w for w in words if sounds_like_wake(w["text"])), None)
            if self.wake is None:
                return
        # Walk the words after "Gibson" the way WakeSpotter does: the command ends at "done", at a pause (confirmed
        # by someone speaking again, or by silence once the streaming model has had time to report speech), at
        # another "Gibson", or after max_words / 12 s.
        cmd, prev = [], self.wake["end"]
        for w in words:
            if w["start"] <= self.wake["start"]:
                continue
            if sounds_like_wake(w["text"]):
                if cmd:
                    return self._fire(cmd, prev)
                self.wake, prev = w, w["end"]   # "Gibson ... Gibson, set ...": start from the later one
                continue
            if norm(w["text"]) in FAST_STOP_WORDS:
                return self._fire(cmd, w["end"]) if cmd else self._drop(w["end"])
            gap = self.end_gap if len(cmd) >= 3 else self.short_gap
            if w["start"] - prev > gap:
                return self._fire(cmd, prev) if cmd else self._drop(prev)
            cmd.append(w)
            prev = w["end"]
            if len(cmd) >= self.max_words or prev - self.wake["end"] > 12:
                return self._fire(cmd, prev)
        gap = self.end_gap if len(cmd) >= 3 else self.short_gap
        if now - self.stream_lag >= prev + gap or now - prev >= self.max_wait + self.stream_lag:
            return self._fire(cmd, prev) if cmd else self._drop(prev)

    def _drop(self, end):
        self.log("\n  (fast: wake word, but no command followed)")
        self.handled, self.wake = end, None

    def _fire(self, after, end):
        wake, self.wake, self.handled = self.wake, None, end
        t = time.perf_counter()
        text = self.tr.command_text(wake["start"], end)
        took = time.perf_counter() - t
        if text is None:
            heard = " ".join(w["text"] for w in after)
            self.log(f"\n  (fast: no 'Gibson' in the 30B reading of {heard!r}; leaving it to the transcript)")
            return
        if not text:
            self.log("\n  (fast: the 30B heard 'Gibson' but nothing after it)")
            return
        self.log(f"\n  (fast: command ended at {end:.1f}s, sent at {self.tr.now:.1f}s audio time, 30B {took:.2f}s)")
        self.send(text, wake["spk"], wake["start"])


class CommandSender:
    """Posts commands to the app's /ufotw/voice from a worker thread and prints what the app did."""

    def __init__(self, app_url, dry_run=False, session=None, log=print):
        self.url = app_url.rstrip("/") + "/ufotw/voice"
        self.dry_run, self.session, self.log = dry_run, session, log   # the app logs commands in the session folder
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def send(self, text, speaker=None, t=None):
        self.log(f"\n  >> command{' (dry run)' if self.dry_run else ''}: {text!r}")
        self.q.put(dict(text=text, speaker=speaker, dry_run=self.dry_run, session=self.session,
                        t=round(t, 2) if t is not None else None))

    def close(self, timeout=30):
        self.q.put(None)
        self.thread.join(timeout)

    def _run(self):
        with httpx.Client(timeout=40) as client:
            while (cmd := self.q.get()) is not None:
                try:
                    r = client.post(self.url, json=cmd)
                    r.raise_for_status()
                    d = r.json()
                    done = "; ".join(d["applied"] + [f"NOT {x}" for x in d["rejected"]]) or d.get("error") or "nothing"
                    self.log(f"\n  << {done}  ({d.get('llm_s') or 0:.1f}s)")
                except Exception as e:
                    self.log(f"\n  << command failed: {e}")


def split_terms(text):
    """Comma- or newline-separated terms; lines starting with # are comments."""
    return [t.strip() for line in (text or "").splitlines() if not line.lstrip().startswith("#")
            for t in line.split(",") if t.strip()]


def app_terms(app_url):
    """Context terms from the running app: the wake word, active characters' names, the session terms the GM
    entered (NPCs, places), the characters' hold pools and their playbooks. Only what's at the table, so the
    speech model isn't primed with words nobody will say (no "Vampire" without a Vampire)."""
    from .voice import COMMON_POOLS, hold_names_from_moves
    base = app_url.rstrip("/")
    chars = [c for c in httpx.get(base + "/ufotw/characters", timeout=5).json() if c.get("active", True)]
    names = hold_names_from_moves(httpx.get(base + "/ufotw/reference-moves", timeout=5).json())
    try:
        session = split_terms(httpx.get(base + "/ufotw/voice/terms", timeout=5).json().get("session_terms"))
    except Exception:
        session = []   # an older server without session terms
    pools = [names[c["playbook"]] for c in chars if c["playbook"] in names]
    for c in chars:
        pools += list((c.get("hold") or {}).keys())
    playbooks = [re.sub(r"^The\s+", "", c["playbook"]) for c in chars if c.get("playbook")]
    terms = (["Gibson"] + [c["name"] for c in chars] + session + pools + COMMON_POOLS + ["Intel", "Gear", "Doom", "XP"]
             + playbooks)
    seen, out = set(), []
    for t in terms:
        if t.lower() not in seen:
            seen.add(t.lower()); out.append(t)
    return out

"""Spot "Gibson, <command>" in the live transcript and hand the command to the app.

WakeSpotter watches committed words (LiveTranscriber.on_word) and decides when a command has ended:
a pause of `end_gap` s in the audio after its last word. Whether anyone is still talking comes from the
fast streaming model (heard_after), not from the 30B model's uncommitted words, which on quiet audio are
often invented text that would hold a command back for seconds. CommandSender posts commands to POST /ufotw/voice from a background
thread, so the ASR loop never waits on the LLM.
"""
import queue
import re
import threading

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


class CommandSender:
    """Posts commands to the app's /ufotw/voice from a worker thread and prints what the app did."""

    def __init__(self, app_url, dry_run=False, log=print):
        self.url = app_url.rstrip("/") + "/ufotw/voice"
        self.dry_run, self.log = dry_run, log
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def send(self, text, speaker=None, t=None):
        self.log(f"\n  >> command{' (dry run)' if self.dry_run else ''}: {text!r}")
        self.q.put(dict(text=text, speaker=speaker, dry_run=self.dry_run))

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


def app_terms(app_url):
    """Context terms from the running app: the wake word, active characters' names and their hold pools."""
    from .voice import COMMON_POOLS, hold_names_from_moves
    base = app_url.rstrip("/")
    chars = [c for c in httpx.get(base + "/ufotw/characters", timeout=5).json() if c.get("active", True)]
    names = hold_names_from_moves(httpx.get(base + "/ufotw/reference-moves", timeout=5).json())
    pools = [names[c["playbook"]] for c in chars if c["playbook"] in names]
    for c in chars:
        pools += list((c.get("hold") or {}).keys())
    terms = ["Gibson"] + [c["name"] for c in chars] + pools + COMMON_POOLS + ["Intel", "Gear", "Doom", "XP"]
    return list(dict.fromkeys(terms))

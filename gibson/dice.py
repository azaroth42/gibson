"""Dice rolls from the overhead camera: settle detection, before/after diff, per-die value reading.

Pipeline (steps 2 and 3 of the plan; step 1, a trained RF-DETR/YOLO die detector, waits for the final camera):
  3. watch the table at low resolution; when motion stops for SETTLE_S, take a full-resolution still and diff
     it against the still from before the motion. Changed, die-sized regions where something *appeared* are
     candidate dice (regions where something was removed are ignored). Touching dice are split by area.
  2. each die is cropped tightly from its own region (rotated upright, neighbours masked out) and read by
     - a pip counter (OpenCV blobs on the top face), and
     - Qwen3.5-4B (mlx-vlm), asked for a single digit about that one die.
     When they agree the read is "sure"; otherwise the VLM's answer is reported as "unsure".
  Dice knocked aside by the roll (vanished from one spot, reappeared elsewhere with the same face and colour)
  are reported as "moved" and left out of the total.

Each roll is printed, appended to <session>/dice.jsonl (wall-clock time, so it lines up with gibson.listen's
transcript), and saved as stills: <session>/dice/roll_NNNN_{before,after,boxes}.png and per-die crops.

    python -m gibson.dice --session 2026-11-29-dicetest            # live, camera "Angetube", 4K stills
    python -m gibson.dice --before a.png --after b.png             # offline test on two stills
"""
import argparse
import json
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .capture import camera_names

VLM_MODEL = "Qwen/Qwen3.5-4B"
SCENE_CHANGE = 0.03     # more than this fraction of the frame changed: board/lighting change, not a roll
VLM_PROMPT = ("This is a close-up of one six-sided die seen from above. What number is on the top face? The face "
              "shows either pips (dots, count them) or a printed numeral (read it). Answer with a single digit from 1 to 6.")


# ---------------------------------------------------------------- camera
class Camera:
    """Latest full-resolution BGR frame from an AVFoundation camera via ffmpeg (raw frames over a pipe)."""

    def __init__(self, camera="Angetube", size=(3840, 2160), fps=30, read_fps=8):
        matches = [c for c in camera_names() if camera.lower() in c.lower()]
        if not matches:
            raise ValueError(f"no camera matching {camera!r}; cameras: {camera_names()}")
        self.name, (self.w, self.h) = matches[0], size
        self.cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "avfoundation",
                    "-framerate", str(fps), "-video_size", f"{self.w}x{self.h}", "-pixel_format", "nv12",
                    "-i", f"{self.name}:none", "-vf", f"fps={read_fps}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
        self.frame, self.t, self.n = None, 0.0, 0
        self._lock = threading.Lock()

    def start(self):
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self._read, daemon=True).start()
        t0 = time.time()
        while self.frame is None:
            if self.proc.poll() is not None:
                raise RuntimeError("ffmpeg exited: " + self.proc.stderr.read().decode(errors="replace").strip())
            if time.time() - t0 > 15:
                raise RuntimeError("no frames from camera after 15 s")
            time.sleep(0.05)
        return self

    def _read(self):
        size = self.w * self.h * 3
        while True:
            buf = bytearray()
            while len(buf) < size:
                chunk = self.proc.stdout.read(size - len(buf))
                if not chunk:
                    return
                buf += chunk
            with self._lock:
                self.frame = np.frombuffer(bytes(buf), np.uint8).reshape(self.h, self.w, 3)
                self.t, self.n = time.time(), self.n + 1

    def latest(self):
        with self._lock:
            return self.frame, self.t, self.n

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# ---------------------------------------------------------------- step 3: what changed
def die_pixels(comp, hsv, tv, ts):
    """Within a changed region, keep pixels that look like a die rather than its shadow: saturated, much darker
    than the table, or bright (pips). Shadows are only somewhat darker and as unsaturated as the table."""
    v, sat = hsv[..., 2].astype(np.int16), hsv[..., 1].astype(np.int16)
    die = comp & ((sat > ts + 15) | (v < 0.75 * tv) | (v > max(1.15 * tv, tv + 25)))
    m = cv2.morphologyEx(die.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))   # fill pips
    cnts = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    filled = np.zeros_like(m)
    cv2.drawContours(filled, cnts, -1, 1, thickness=cv2.FILLED)
    return cv2.morphologyEx(filled, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))


def split_dice(mask, die_px):
    """Split a blob of touching dice. Each die's core (pixels deeper than ~0.55 of the deepest distance to the
    blob edge) is a seed; the narrow necks where dice touch fall below that. Every blob pixel then goes to its
    nearest core. Returns one boolean mask per die."""
    if mask.sum() == 0:
        return []
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    core = (dist > max(0.55 * dist.max(), 0.22 * die_px)).astype(np.uint8)
    n, cores = cv2.connectedComponents(core)
    if n <= 2:
        return [mask.astype(bool)]
    d = np.stack([cv2.distanceTransform((cores != j).astype(np.uint8), cv2.DIST_L2, 5) for j in range(1, n)])
    owner = d.argmin(axis=0)
    return [(owner == j) & (mask > 0) for j in range(n - 1)]


def changed_dice(before, after, die_px=40):
    """Die-sized regions that changed between two stills. Returns a list of
    dict(kind="appeared"|"removed", rect=minAreaRect, mask=full-frame uint8 mask of that die)."""
    b = cv2.GaussianBlur(before, (5, 5), 0).astype(np.int16)
    a = cv2.GaussianBlur(after, (5, 5), 0).astype(np.int16)
    diff = np.abs(a - b).max(axis=2).astype(np.uint8)
    mask = (diff > 40).astype(np.uint8) * 255
    if mask.mean() / 255 > SCENE_CHANGE:          # the projected board or the lighting changed, not a roll
        return None
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    hsv_a, hsv_b = cv2.cvtColor(after, cv2.COLOR_BGR2HSV), cv2.cvtColor(before, cv2.COLOR_BGR2HSV)
    tv_a, ts_a = np.median(hsv_a[..., 2]), np.median(hsv_a[..., 1])
    tv_b, ts_b = np.median(hsv_b[..., 2]), np.median(hsv_b[..., 1])
    die_area = die_px * die_px
    out = []
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 0.35 * die_area or area > 6.5 * die_area or max(w, h) > 5 * die_px:
            continue
        comp = (labels == i)
        # appeared or removed? the side that looks less like bare table has the object. "Table" is measured
        # from the frames themselves (room lighting varies a lot), not a fixed brightness.
        def objectness(hsv, tv, ts):
            v, s = hsv[..., 2][comp].astype(float), hsv[..., 1][comp].astype(float)
            return float(np.mean((v < 0.7 * tv) | (s > ts + 40)))
        kind = "appeared" if objectness(hsv_a, tv_a, ts_a) > objectness(hsv_b, tv_b, ts_b) else "removed"
        hsv, tv, ts = (hsv_a, tv_a, ts_a) if kind == "appeared" else (hsv_b, tv_b, ts_b)
        for m in split_dice(die_pixels(comp, hsv, tv, ts), die_px):
            m8 = m.astype(np.uint8)
            cnts = cv2.findContours(m8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
            if not cnts:
                continue
            rect = cv2.minAreaRect(max(cnts, key=cv2.contourArea))
            (rw, rh) = rect[1]
            if min(rw, rh) < 0.5 * die_px or max(rw, rh) > 2.0 * die_px:
                continue
            if m8.sum() / max(1.0, rw * rh) < 0.5:                         # dice are solid squares (marbled ones less so)
                continue
            vv, ss = hsv[..., 2][m8 > 0].astype(float), hsv[..., 1][m8 > 0].astype(float)
            if vv.mean() > 0.95 * tv or np.mean((vv < 0.75 * tv) | (ss > ts + 15)) < 0.5:
                continue        # dice are not brighter than the table and mostly dark or coloured; projected light is
            out.append(dict(kind=kind, rect=rect, mask=m8))
    return out


def die_crop(img, die, table_bgr, margin=0.12):
    """Upright, tight crop of one die's top face; pixels outside this die's mask are painted table colour."""
    (cx, cy), (rw, rh), ang = die["rect"]
    side = int(max(rw, rh) * (1 + margin))
    M = cv2.getRotationMatrix2D((cx, cy), ang, 1.0)
    rot = cv2.warpAffine(img, M, (img.shape[1], img.shape[0]), flags=cv2.INTER_CUBIC)
    msk = cv2.warpAffine(cv2.dilate(die["mask"], np.ones((5, 5), np.uint8)), M, (img.shape[1], img.shape[0]))
    s, x0, y0 = side // 2, int(cx), int(cy)
    crop = rot[max(0, y0 - s):y0 + s, max(0, x0 - s):x0 + s].copy()
    m = msk[max(0, y0 - s):y0 + s, max(0, x0 - s):x0 + s]
    crop[m == 0] = table_bgr
    return crop


# ---------------------------------------------------------------- step 2: read a die
def count_pips(crop):
    """Pips = small round blobs that contrast with the die body (light pips on dark dice or vice versa)."""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    h, w = g.shape
    inner = g[int(h * .15):int(h * .85), int(w * .15):int(w * .85)]
    if inner.size == 0:
        return None
    body = np.median(inner)
    best = None
    for sign in (1, -1):                                    # light pips, then dark pips
        dev = (g - body) * sign
        pm = (dev > max(35, 0.5 * np.percentile(np.abs(inner - body), 98))).astype(np.uint8)
        pm[:int(h * .08)], pm[-int(h * .08):], pm[:, :int(w * .08)], pm[:, -int(w * .08):] = 0, 0, 0, 0
        n, _, st, _ = cv2.connectedComponentsWithStats(pm)
        face = h * w
        blobs = [st[j] for j in range(1, n) if face / 400 <= st[j][4] <= face / 12
                 and 0.5 <= st[j][2] / max(1, st[j][3]) <= 2.0]
        if 1 <= len(blobs) <= 6 and (best is None or len(blobs) > best):
            best = len(blobs)
    return best


class VLMReader:
    def __init__(self, model_id=VLM_MODEL):
        from mlx_vlm import load
        from mlx_vlm.prompt_utils import apply_chat_template
        from mlx_vlm.utils import load_config
        self.model, self.processor = load(model_id)
        self.prompt = apply_chat_template(self.processor, load_config(model_id), VLM_PROMPT, num_images=1,
                                          enable_thinking=False)

    def read(self, crop_path):
        from mlx_vlm import generate
        out = generate(self.model, self.processor, self.prompt, image=[str(crop_path)], max_tokens=6,
                       temperature=0.0, verbose=False)
        m = re.search(r"[1-6]", out.text if hasattr(out, "text") else str(out))
        return int(m.group()) if m else None


def fuse(vlm_value, pips):
    """Combine the two readers. On 19 hand-checked dice (2026-11-29) Qwen3.5-4B got 16 and the pip counter 13, with
    no overlap in their mistakes: the VLM undercounts dense 6s and misreads a marbled 1; the pip counter is reliable
    exactly at 1 and 6 (a lone blob, two neat rows of three) and wobbly in between. So trust the pip counter when it
    says 1 or 6, otherwise the VLM."""
    if pips in (1, 6):
        return pips
    return vlm_value if vlm_value is not None else pips


def die_colour(img, die):
    return np.median(img[die["mask"] > 0].reshape(-1, 3), axis=0).astype(float)


def read_roll(before, after, outdir, stem, vlm=None, die_px=40, expect=2):
    """Find and read the dice that appeared between two stills; save stills, crops and an annotated image.

    A die knocked aside by the roll disappears from one spot and reappears elsewhere, same colour and usually
    still showing the same face (it slides rather than rolls). Removed dice are read from the before still;
    an appeared die matching a removed one (value and colour) is reported as "moved" and left out of the total,
    but only while more than `expect` dice appeared (a player may also grab an old die and roll it).
    Returns (rolled, moved)."""
    outdir.mkdir(parents=True, exist_ok=True)
    table_a = np.median(after.reshape(-1, 3), axis=0).astype(np.uint8)
    table_b = np.median(before.reshape(-1, 3), axis=0).astype(np.uint8)
    found = changed_dice(before, after, die_px)
    if found is None:
        cv2.imwrite(str(outdir / f"{stem}_after.png"), after)
        return None, None
    found.sort(key=lambda d: (d["rect"][0][0], d["rect"][0][1]))

    def read(img, d, table, name):
        crop = die_crop(img, d, table)
        big = cv2.resize(crop, (crop.shape[1] * 4, crop.shape[0] * 4), interpolation=cv2.INTER_LANCZOS4)
        cp = outdir / f"{stem}_{name}.png"
        cv2.imwrite(str(cp), big)
        pips = count_pips(big)
        v = vlm.read(cp) if vlm else None
        (cx, cy), _, _ = d["rect"]
        return dict(value=fuse(v, pips), sure=v is not None and pips is not None and v == pips,
                    vlm=v, pips=pips, x=int(cx), y=int(cy), side=int(max(d["rect"][1])), crop=cp.name,
                    colour=die_colour(img, d))

    appeared = [read(after, d, table_a, f"die{k}") for k, d in enumerate(x for x in found if x["kind"] == "appeared")]
    removed = [read(before, d, table_b, f"gone{k}") for k, d in enumerate(x for x in found if x["kind"] == "removed")]

    # knocked-aside dice: same value, similar colour as something that vanished; most similar first
    pairs = []
    for i, a in enumerate(appeared):
        for j, r in enumerate(removed):
            if a["value"] is not None and a["value"] == r["value"]:
                dist = float(np.linalg.norm(a["colour"] - r["colour"]))
                if dist < 40:
                    pairs.append((dist, i, j))
    moved_idx, used = set(), set()
    for dist, i, j in sorted(pairs):
        if len(appeared) - len(moved_idx) <= expect:
            break
        if i not in moved_idx and j not in used:
            moved_idx.add(i); used.add(j)
            appeared[i]["moved_from"] = [removed[j]["x"], removed[j]["y"]]
    rolled = [a for i, a in enumerate(appeared) if i not in moved_idx]
    moved = [a for i, a in enumerate(appeared) if i in moved_idx]

    ann = after.copy()
    for d, a in zip([x for x in found if x["kind"] == "appeared"], appeared):
        colour = (255, 128, 0) if a in moved else (0, 200, 0) if a["sure"] else (0, 0, 255)
        box = cv2.boxPoints(d["rect"]).astype(int)
        cv2.drawContours(ann, [box], 0, colour, 2)
        label = (f"moved {a['value']}" if a in moved else str(a["value"] if a["value"] is not None else "?"))
        cv2.putText(ann, label, (a["x"] + 22, a["y"] - 12), cv2.FONT_HERSHEY_SIMPLEX, 1.0, colour, 2)
        if a in moved:
            cv2.arrowedLine(ann, tuple(a["moved_from"]), (a["x"], a["y"]), colour, 2, tipLength=0.08)
    cv2.imwrite(str(outdir / f"{stem}_before.png"), before)
    cv2.imwrite(str(outdir / f"{stem}_after.png"), after)
    cv2.imwrite(str(outdir / f"{stem}_boxes.png"), ann)
    for a in appeared + removed:
        a.pop("colour")
    return rolled, moved


def describe(results, moved=()):
    note = f"   [{len(moved)} knocked aside: " + ", ".join(str(m["value"]) for m in moved) + "]" if moved else ""
    if not results:
        return "no new dice found" + note
    vals = [r["value"] for r in results]
    parts = " + ".join(str(v) if v is not None else "?" for v in vals)
    total = sum(v for v in vals if v is not None)
    unsure = sum(not r["sure"] for r in results)
    return f"{parts} = {total}" + (f"   ({unsure} unsure)" if unsure else "") + note


# ---------------------------------------------------------------- live loop
def small_gray(frame):
    return cv2.GaussianBlur(cv2.cvtColor(cv2.resize(frame, (640, 360), interpolation=cv2.INTER_AREA),
                                         cv2.COLOR_BGR2GRAY), (5, 5), 0)


def sharpness(frame):
    g = cv2.cvtColor(cv2.resize(frame, (960, 540), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_32F).var())


def sharpest(cam, frame, wait_s):
    """The webcam's autofocus hunts after a hand passes over the table: keep the sharpest frame for wait_s."""
    best, best_s, last_n, t0 = frame.copy(), sharpness(frame), -1, time.time()
    while time.time() - t0 < wait_s:
        f, _, n = cam.latest()
        if n != last_n:
            last_n, sh = n, sharpness(f)
            if sh > best_s:
                best, best_s = f.copy(), sh
        time.sleep(0.03)
    return best


def live(args):
    sess = Path(args.out) / (args.session or datetime.now().strftime("%Y-%m-%d-%H%M%S"))
    stills = sess / "dice"
    stills.mkdir(parents=True, exist_ok=True)
    log = open(sess / "dice.jsonl", "a")
    vlm = None if args.no_vlm else VLMReader()
    cam = Camera(args.camera, size=tuple(int(v) for v in args.size.lower().split("x"))).start()
    print(f"camera: {cam.name}; session {sess}. Roll when ready (Ctrl-C to stop).", flush=True)
    stop = threading.Event()
    import signal
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    frame, _, n = cam.latest()
    roll_no = len(list(stills.glob("roll_*_after.png")))      # continue numbering across restarts
    prev, stable, still_since, moving = small_gray(frame), frame.copy(), time.time(), False
    last_n = n
    try:
        while not stop.is_set():
            frame, t, n = cam.latest()
            if n == last_n:
                time.sleep(0.02); continue
            last_n = n
            g = small_gray(frame)
            motion = int((cv2.absdiff(g, prev) > 18).sum())     # changed pixels at 640x360
            prev = g
            if motion > args.motion:
                if not moving and args.verbose:
                    print(f"  motion {motion} px", flush=True)
                moving, still_since = True, t
            elif moving and t - still_since >= args.settle:
                moving = False
                after = sharpest(cam, frame, args.focus_wait)
                roll_no += 1
                stem = f"roll_{roll_no:04d}"
                t0 = time.time()
                res, moved = read_roll(stable, after, stills, stem, vlm, args.die_px, args.expect)
                if res is None:
                    print(f"[{datetime.fromtimestamp(t).strftime('%H:%M:%S')}] board or lighting changed; "
                          "new reference still", flush=True)
                    stable = after
                    continue
                ev = dict(t=round(t, 3), time=datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds"),
                          roll=roll_no, dice=res, moved=moved,
                          total=sum(r["value"] for r in res if r["value"] is not None),
                          read_s=round(time.time() - t0, 2))
                log.write(json.dumps(ev) + "\n"); log.flush()
                print(f"[{ev['time'][11:19]}] roll {roll_no}: {describe(res, moved)}   ({ev['read_s']} s)", flush=True)
                stable = after
            elif not moving and t - still_since > 5:
                stable, still_since = frame.copy(), t            # follow slow lighting changes
    finally:
        cam.stop(); log.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session"); ap.add_argument("--out", default="recordings")
    ap.add_argument("--camera", default="Angetube")
    ap.add_argument("--size", default="3840x2160", help="camera capture size (stills are read at this size)")
    ap.add_argument("--die-px", type=int, default=40, help="typical die side in pixels at this camera height and size")
    ap.add_argument("--settle", type=float, default=0.8, help="seconds without motion before reading")
    ap.add_argument("--motion", type=int, default=40,
                    help="changed pixels (at 640x360) that count as motion; one tumbling die is ~120, noise 1-2")
    ap.add_argument("--focus-wait", type=float, default=1.5, help="seconds to wait for autofocus; sharpest frame wins")
    ap.add_argument("--no-vlm", action="store_true", help="pip counter only")
    ap.add_argument("--expect", type=int, default=2,
                    help="dice per roll (PbtA: 2). Knocked-aside dice are only discounted above this count")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--before"); ap.add_argument("--after")
    args = ap.parse_args()
    if args.before:
        vlm = None if args.no_vlm else VLMReader()
        res, moved = read_roll(cv2.imread(args.before), cv2.imread(args.after), Path(args.out) / "dice-offline",
                               "offline", vlm, args.die_px, args.expect)
        if res is None:
            print("board or lighting changed (no roll)"); return
        print(describe(res, moved)); print(json.dumps(dict(rolled=res, moved=moved), indent=1)); return
    live(args)


if __name__ == "__main__":
    main()

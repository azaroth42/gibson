"""Table capture: microphone (and optionally camera) -> session archive + live 16 kHz stream for ASR.

The archive is written independently of the ASR consumer, so a crash or slowdown in transcription
never loses audio. Audio is archived as FLAC at the device's native rate with all channels; the ASR
stream is mono 16 kHz float32. Timestamps everywhere are seconds of captured audio since the session
started (sample counts, not wall clock), so transcripts line up with the archive.
"""
import json
import queue
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf
import soxr

ASR_SR = 16000


def list_devices():
    """Printable list of audio inputs (sounddevice) and cameras (ffmpeg/AVFoundation)."""
    lines = ["Audio inputs:"]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"]:
            lines.append(f"  [{i}] {d['name']}  ({d['max_input_channels']} ch, {d['default_samplerate']:.0f} Hz)")
    lines.append("Cameras:")
    lines += [f"  {name}" for name in camera_names()]
    return "\n".join(lines)


def find_audio_device(name):
    """Index of the first input device whose name contains `name` (case-insensitive)."""
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] and name.lower() in d["name"].lower():
            return i
    raise ValueError(f"no audio input matching {name!r}\n{list_devices()}")


def camera_names():
    r = subprocess.run(["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                       capture_output=True, text=True)
    names, in_video = [], False
    for line in r.stderr.splitlines():
        if "video devices" in line:
            in_video = True
        elif "audio devices" in line:
            in_video = False
        elif in_video and (m := re.search(r"\]\s*\[\d+\]\s*(.+?)(?:\s+\[uid:.*)?$", line)):
            names.append(m.group(1).strip())
    return names


class AudioCapture:
    """Microphone capture. Archives to <session_dir>/audio.flac; `blocks()` yields 16 kHz mono float32."""

    def __init__(self, device="Angetube", session_dir=None, samplerate=None, block_s=0.1):
        self.device = find_audio_device(device) if isinstance(device, str) else device
        info = sd.query_devices(self.device)
        self.device_name = info["name"]
        self.channels = info["max_input_channels"]
        self.samplerate = int(samplerate or info["default_samplerate"])
        self.block = int(self.samplerate * block_s)
        self.session_dir = Path(session_dir) if session_dir else None
        self._archive_q, self._asr_q = queue.Queue(), queue.Queue()
        self._resampler = (None if self.samplerate == ASR_SR else
                           soxr.ResampleStream(self.samplerate, ASR_SR, 1, dtype="float32"))
        self.frames = 0          # native-rate frames captured
        self.overflows = 0       # PortAudio input overflows (dropped audio)
        self.started_at = None   # wall-clock ISO time of the first sample
        self.t0 = None           # time.perf_counter() at the first sample
        self.started_epoch = None  # Unix time of the first sample (video frame pts use the same clock)
        self._running = False

    # PortAudio thread: keep it minimal
    def _callback(self, indata, frames, time_info, status):
        if status.input_overflow:
            self.overflows += 1
        if self.t0 is None:
            self.t0 = time.perf_counter() - frames / self.samplerate
            self.started_epoch = time.time() - frames / self.samplerate
            self.started_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        self.frames += frames
        data = indata.copy()
        self._archive_q.put(data)
        self._asr_q.put(data)

    def _archive(self):
        path = self.session_dir / "audio.flac"
        with sf.SoundFile(path, "w", samplerate=self.samplerate, channels=self.channels,
                          format="FLAC", subtype="PCM_24") as f:
            while self._running or not self._archive_q.empty():
                try:
                    f.write(self._archive_q.get(timeout=0.5))
                except queue.Empty:
                    pass

    def start(self):
        self._running = True
        if self.session_dir:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            self._writer = threading.Thread(target=self._archive, name="audio-archive", daemon=True)
            self._writer.start()
        self._stream = sd.InputStream(device=self.device, channels=self.channels, samplerate=self.samplerate,
                                      blocksize=self.block, dtype="float32", callback=self._callback)
        self._stream.start()
        return self

    def stop(self):
        if not self._running:
            return
        self._stream.stop(); self._stream.close()
        self._running = False
        if self.session_dir:
            self._writer.join()

    @property
    def seconds(self):
        return self.frames / self.samplerate

    def backlog_s(self):
        """Audio captured but not yet consumed by blocks(), in seconds."""
        return self._asr_q.qsize() * self.block / self.samplerate

    def blocks(self):
        """16 kHz mono float32 blocks, in capture order, until stop() and the queue is drained."""
        while self._running or not self._asr_q.empty():
            try:
                data = self._asr_q.get(timeout=0.5)
            except queue.Empty:
                continue
            mono = data.mean(axis=1) if data.ndim == 2 else data
            yield mono if self._resampler is None else self._resampler.resample_chunk(mono)

    def meta(self):
        return dict(device=self.device_name, samplerate=self.samplerate, channels=self.channels,
                    started_at=self.started_at, started_epoch=self.started_epoch, seconds=round(self.seconds, 2), overflows=self.overflows)


class FileSource:
    """Stand-in for AudioCapture that plays a file at real-time pace (or as fast as consumed)."""

    def __init__(self, path, start=0.0, duration=None, realtime=True, block_s=0.1):
        with sf.SoundFile(path) as f:
            sr = f.samplerate
            f.seek(int(start * sr))
            audio = f.read(int(duration * sr) if duration else -1, dtype="float32", always_2d=True)
        audio = audio.mean(axis=1)
        self.audio = audio if sr == ASR_SR else soxr.resample(audio, sr, ASR_SR)
        self.realtime, self.block = realtime, int(ASR_SR * block_s)
        self.t0 = None
        self.device_name, self.samplerate, self.channels, self.overflows = str(path), ASR_SR, 1, 0
        self.started_at, self.frames = None, 0

    def start(self):
        return self

    def stop(self):
        pass

    @property
    def seconds(self):
        return self.frames / ASR_SR

    def backlog_s(self):
        if not self.realtime or self.t0 is None:
            return 0.0
        return max(0.0, min(time.perf_counter() - self.t0, len(self.audio) / ASR_SR) - self.seconds)

    def blocks(self):
        self.t0 = time.perf_counter()
        self.started_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        for i in range(0, len(self.audio), self.block):
            chunk = self.audio[i:i + self.block]
            if self.realtime:
                wait = (i + len(chunk)) / ASR_SR - (time.perf_counter() - self.t0)
                if wait > 0:
                    time.sleep(wait)
            self.frames = i + len(chunk)
            yield chunk

    def meta(self):
        return dict(device=self.device_name, samplerate=ASR_SR, channels=1, started_at=self.started_at,
                    seconds=round(self.seconds, 2), overflows=0)


class VideoCapture:
    """Camera recording via ffmpeg (AVFoundation, hardware HEVC) to <session_dir>/video.mkv.

    Matroska survives an abrupt stop. Frames are recorded with wall-clock Unix timestamps (-copyts);
    stop() reads the first frame's time into `first_frame_epoch`, then remuxes the file to start at 0
    so players behave. Session time of video time v = v + first_frame_epoch - audio started_epoch.
    If the process dies before stop(), the raw file keeps the Unix timestamps.
    """

    def __init__(self, camera="Angetube", session_dir=".", size="1920x1080", fps=30, out_fps=15, bitrate="3M"):
        matches = [c for c in camera_names() if camera.lower() in c.lower()]
        if not matches:
            raise ValueError(f"no camera matching {camera!r}; cameras: {camera_names()}")
        self.camera, self.path = matches[0], Path(session_dir) / "video.mkv"
        self.cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "avfoundation", "-use_wallclock_as_timestamps", "1",
                    "-framerate", str(fps), "-video_size", size, "-pixel_format", "nv12",
                    "-i", f"{self.camera}:none",
                    "-copyts", "-c:v", "hevc_videotoolbox", "-b:v", bitrate, "-r", str(out_fps), str(self.path)]
        self.started_at = None
        self.first_frame_epoch = None

    def start(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.path.with_suffix(".log"), "w")
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._log)
        self.started_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        time.sleep(1.0)
        if self.proc.poll() is not None:
            raise RuntimeError(f"ffmpeg exited: {self.path.with_suffix('.log').read_text().strip()}")
        return self

    def stop(self):
        if self.proc.poll() is None:
            try:
                self.proc.communicate(b"q", timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.terminate(); self.proc.wait(5)
        self._log.close()
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0",
                                str(self.path)], capture_output=True, text=True)
        try:
            self.first_frame_epoch = float(probe.stdout.strip())
        except ValueError:
            return  # no frames written
        tmp = self.path.with_name("video.remux.mkv")
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(self.path),
                            "-c", "copy", str(tmp)])
        if r.returncode == 0:
            tmp.replace(self.path)

    def meta(self):
        return dict(camera=self.camera, file=self.path.name, started_at=self.started_at,
                    first_frame_epoch=self.first_frame_epoch, command=" ".join(self.cmd))


def write_meta(session_dir, **parts):
    path = Path(session_dir) / "meta.json"
    meta = json.loads(path.read_text()) if path.exists() else {}
    meta.update(parts)
    path.write_text(json.dumps(meta, indent=1))

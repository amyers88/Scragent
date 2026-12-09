"""ffmpeg helpers (PRD 7.3): extract audio, sample frames, transcribe locally."""
from __future__ import annotations

import json
import subprocess
from functools import lru_cache
from pathlib import Path

from ..config import Config


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=True)


def probe(path: str) -> dict:
    out = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                "-show_streams", path]).stdout
    return json.loads(out)


def duration_and_streams(path: str) -> tuple[float, bool, bool]:
    info = probe(path)
    kinds = {s.get("codec_type") for s in info.get("streams", [])}
    dur = float(info.get("format", {}).get("duration") or 0)
    return dur, "video" in kinds, "audio" in kinds


def extract_audio(video: str, out_wav: Path) -> Path:
    _run(["ffmpeg", "-y", "-v", "error", "-i", video, "-vn", "-ac", "1", "-ar", "16000",
          str(out_wav)])
    return out_wav


def sample_frames(video: str, out_dir: Path, n: int, width: int, duration: float) -> list[str]:
    """Grab n frames evenly spaced through the clip (skipping the very start/end)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(n):
        t = duration * (i + 1) / (n + 1) if duration > 0 else 0
        p = out_dir / f"frame_{i}.jpg"
        _run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1",
              "-vf", f"scale={width}:-2", "-q:v", "4", str(p)])
        if p.exists():
            paths.append(str(p))
    return paths


@lru_cache(maxsize=1)
def _whisper(model_size: str, device: str, compute_type: str):
    from faster_whisper import WhisperModel
    return WhisperModel(model_size, device=device, compute_type=compute_type)


def transcribe(wav: Path, cfg: Config) -> str:
    model = _whisper(cfg.get("process.transcription.model_size", "base"),
                     cfg.get("process.transcription.device", "cpu"),
                     cfg.get("process.transcription.compute_type", "int8"))
    segments, _ = model.transcribe(str(wav), vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip()


def understand(video: str, reel_id: int, cfg: Config) -> tuple[str, list[str]]:
    """Return (transcript, frame_paths) for a video file."""
    work = cfg.media_dir / f"{reel_id}_work"
    work.mkdir(parents=True, exist_ok=True)
    duration, has_video, has_audio = duration_and_streams(video)
    transcript = ""
    if has_audio and cfg.get("process.transcription.enabled", True):
        transcript = transcribe(extract_audio(video, work / "audio.wav"), cfg)
    frames: list[str] = []
    if has_video:
        frames = sample_frames(video, work, int(cfg.get("process.frames_per_reel", 4)),
                               int(cfg.get("process.frame_width", 512)), duration)
    return transcript, frames

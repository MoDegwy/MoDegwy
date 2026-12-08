"""فيديوهات الشرح: بيانات الفيديو، وإطار عند كل تغيّر في الشاشة، وتفريغ الصوت إن أمكن.

التفريغ يتم محليًّا فقط (faster-whisper)، حتى لا يخرج الصوت من بيئة العمل.
يُحدَّد مجلد النموذج بالمتغير WHISPER_MODEL_DIR؛ إن لم يتوفر يُسجَّل تحذير ويُكتفى بالإطارات.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from app.kb.model import Chunk, HandlerResult

SCENE_THRESHOLD = float(os.environ.get("VIDEO_SCENE_THRESHOLD", "0.08"))
MAX_FRAMES = int(os.environ.get("VIDEO_MAX_FRAMES", "60"))


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    data = json.loads(out)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    return {
        "duration": round(float(data.get("format", {}).get("duration", 0)), 1),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "width": video.get("width"),
        "height": video.get("height"),
    }


def extract_scene_frames(path: Path, threshold: float = SCENE_THRESHOLD) -> list[tuple[float, bytes]]:
    """إطار أول، ثم إطار عند كل تغيّر واضح في الشاشة. يعيد (الثانية، صورة JPEG)."""
    with tempfile.TemporaryDirectory() as tmp:
        pattern = os.path.join(tmp, "f%04d.jpg")
        proc = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", str(path),
             "-vf", f"select='eq(n\\,0)+gt(scene\\,{threshold})',showinfo,scale=1280:-2",
             "-vsync", "vfr", "-q:v", "4", pattern],
            capture_output=True, text=True,
        )
        times = [float(t) for t in re.findall(r"pts_time:([0-9.]+)", proc.stderr)]
        files = sorted(Path(tmp).glob("f*.jpg"))
        frames = [(times[i] if i < len(times) else 0.0, f.read_bytes()) for i, f in enumerate(files)]
    if len(frames) > MAX_FRAMES:  # تقليل متساوٍ إن كانت التغيّرات كثيرة جدًّا
        step = len(frames) / MAX_FRAMES
        frames = [frames[int(i * step)] for i in range(MAX_FRAMES)]
    return frames


def transcribe(path: Path) -> list[dict] | None:
    model_dir = os.environ.get("WHISPER_MODEL_DIR")
    if not model_dir:
        return None
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return None
    model = WhisperModel(model_dir, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(path), language="ar", vad_filter=True)
    return [{"start": round(s.start, 1), "end": round(s.end, 1), "text": s.text.strip()} for s in segments]


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def handle(path: Path, rel: str, kind: str) -> HandlerResult:
    result = HandlerResult()
    info = probe(path)
    title = path.stem.replace("_", " ")

    frames = extract_scene_frames(path)
    frame_names = []
    for i, (t, blob) in enumerate(frames):
        name = f"video_{Path(rel).stem[:40]}_{i:03d}_{int(t)}s.jpg".replace(" ", "_")
        result.media[name] = blob
        frame_names.append({"t": round(t, 1), "image": name})

    transcript = transcribe(path) if info["has_audio"] else None
    if info["has_audio"] and transcript is None:
        result.warnings.append("الفيديو فيه صوت لم يُفرَّغ بعد: يلزم نموذج التفريغ المحلي (WHISPER_MODEL_DIR).")
    if not info["has_audio"]:
        result.warnings.append("فيديو بلا صوت: تُكتب خطواته من الإطارات المستخرجة.")

    lines = [f"فيديو شرح: {title} (المدة {_clock(info['duration'])})"]
    if transcript:
        lines.append("الشرح الصوتي:")
        lines += [f"[{_clock(s['start'])}] {s['text']}" for s in transcript]
    result.chunks.append(
        Chunk(
            source=rel,
            kind=kind,
            title=title,
            text="\n".join(lines),
            section_path=[title],
            images=[f["image"] for f in frame_names],
            meta={**info, "video_file": rel, "frames": frame_names, "transcribed": bool(transcript)},
        )
    )
    return result

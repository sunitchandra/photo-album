"""Local video metadata, posters and background browser-compatible playback."""

import hashlib
import math
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from PIL import Image

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video-conversion")
jobs = {}
jobs_lock = threading.Lock()


def is_video(path):
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


def inspect(path, stat, fallback):
    import av

    with av.open(str(path)) as container:
        stream = next((s for s in container.streams if s.type == "video"), None)
        if stream is None:
            raise ValueError("No video stream found")
        audio = next((s for s in container.streams if s.type == "audio"), None)
        tags = {**container.metadata, **stream.metadata}
        raw = (
            tags.get("com.apple.quicktime.creationdate")
            or tags.get("creation_time")
            or tags.get("date")
        )
        taken = None
        if raw:
            try:
                taken = (
                    datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    .replace(tzinfo=None)
                    .isoformat(timespec="seconds")
                )
            except (ValueError, TypeError):
                pass
        if taken:
            source = "capture"
        else:
            taken = fallback(
                stat.st_ctime
                if os.name == "nt"
                else getattr(stat, "st_birthtime", None)
            )
            source = "file creation" if taken else None
            if not taken:
                taken = fallback(stat.st_mtime)
                source = "file modified" if taken else "unknown"
        duration = (
            float(container.duration / av.time_base)
            if container.duration is not None
            else (
                float(stream.duration * stream.time_base)
                if stream.duration is not None
                else None
            )
        )
        if duration is not None and (not math.isfinite(duration) or duration < 0):
            duration = None
        lat = lon = None
        location = (
            tags.get("com.apple.quicktime.location.ISO6709")
            or tags.get("location")
            or ""
        )
        match = re.match(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", location)
        if match:
            latitude, longitude = map(float, match.groups())
            if -90 <= latitude <= 90 and -180 <= longitude <= 180:
                lat, lon = latitude, longitude
        return {
            "date": taken,
            "source": source,
            "width": stream.width,
            "height": stream.height,
            "latitude": lat,
            "longitude": lon,
            "duration": duration,
            "video_codec": stream.codec_context.name,
            "audio_codec": audio.codec_context.name if audio else None,
        }


def poster(path, timestamp=None):
    import av

    with av.open(str(path)) as container:
        stream = next((s for s in container.streams if s.type == "video"), None)
        if stream is None:
            raise ValueError("No video stream found")
        if timestamp is not None and timestamp > 0:
            container.seek(int(timestamp * av.time_base), backward=True)
        for frame in container.decode(stream):
            if (
                timestamp is None
                or frame.time is None
                or frame.time >= max(0, timestamp - 0.05)
            ):
                return frame.to_image().convert("RGB")
    raise ValueError("Could not decode a video frame")


def face_frames(path, duration, maximum=12):
    """Sample up to twelve points; this is not exhaustive video recognition."""
    if not duration or duration <= 0:
        yield None, poster(path)
        return
    count = min(maximum, max(1, math.ceil(duration / 5)))
    found = False
    for index in range(count):
        timestamp = max(0.0, (duration * (index + 0.5) / count) - 0.1)
        try:
            frame = poster(path, timestamp)
        except (OSError, ValueError):
            continue
        found = True
        yield timestamp, frame
    if not found:
        raise ValueError("No video frames could be sampled")


def directly_playable(path, video_codec, audio_codec):
    return (
        Path(path).suffix.lower() == ".mp4"
        and video_codec == "h264"
        and audio_codec in (None, "aac", "mp3")
    )


def cache_path(path, data):
    stat = path.stat()
    key = hashlib.sha256(
        f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|h264-aac-v1".encode(
            "utf-8"
        )
    ).hexdigest()
    directory = data / "video-cache"
    directory.mkdir(exist_ok=True)
    return key, directory / f"{key}.mp4"


def prepare(path, data, video_codec, audio_codec, force=False):
    if not force and directly_playable(path, video_codec, audio_codec):
        return {"status": "ready", "direct": True}
    key, target = cache_path(path, data)
    if target.is_file() and target.stat().st_size:
        return {"status": "ready", "direct": False}
    with jobs_lock:
        current = jobs.get(key)
        if current and current["status"] in ("queued", "processing"):
            return dict(current)
        jobs[key] = {"status": "queued", "direct": False}
        executor.submit(convert, path, target, key)
        return dict(jobs[key])


def convert(path, target, key):
    temporary = target.with_suffix(".working.mp4")
    with jobs_lock:
        jobs[key] = {"status": "processing", "direct": False}
    try:
        import imageio_ffmpeg

        initial = path.stat()
        command = [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(temporary),
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=7200,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise RuntimeError(
                result.stderr.decode("utf-8", "replace")[-1500:]
                or "Video conversion failed"
            )
        final = path.stat()
        if initial.st_size != final.st_size or initial.st_mtime_ns != final.st_mtime_ns:
            raise RuntimeError("The source video changed during conversion")
        os.replace(temporary, target)
        with jobs_lock:
            jobs[key] = {"status": "ready", "direct": False}
    except Exception as exc:
        with jobs_lock:
            jobs[key] = {"status": "error", "direct": False, "message": str(exc)}
    finally:
        temporary.unlink(missing_ok=True)


def status(path, data, video_codec, audio_codec, force=False):
    if not force and directly_playable(path, video_codec, audio_codec):
        return {"status": "ready", "direct": True}
    key, target = cache_path(path, data)
    if target.is_file() and target.stat().st_size:
        return {"status": "ready", "direct": False}
    with jobs_lock:
        return dict(jobs.get(key, {"status": "not_started", "direct": False}))


def playable_path(path, data, video_codec, audio_codec, force=False):
    if not force and directly_playable(path, video_codec, audio_codec):
        return path
    _, target = cache_path(path, data)
    return target if target.is_file() and target.stat().st_size else None

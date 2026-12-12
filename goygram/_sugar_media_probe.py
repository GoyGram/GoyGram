from __future__ import annotations

import importlib


def media_duration(path: str) -> int | None:
    from pathlib import Path

    try:
        local = Path(path).resolve(strict=True)
        if not local.is_file():
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    path = str(local)
    ext = local.suffix.lower()
    if ext == ".wav":
        try:
            import wave

            with wave.open(path, "rb") as wf:
                rate = wf.getframerate() or 0
                if rate:
                    secs = int(round(wf.getnframes() / float(rate)))
                    if secs > 0:
                        return secs
        except Exception:
            pass
    try:
        mutagen = importlib.import_module("mutagen")
        audio = mutagen.File(path)
        secs = int(round(float(getattr(getattr(audio, "info", None), "length", 0) or 0)))
        if secs > 0:
            return secs
    except Exception:
        pass
    try:
        import shutil
        import subprocess

        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            result = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    "-i",
                    path,
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                secs = int(round(float(result.stdout.strip() or 0)))
                if secs > 0:
                    return secs
    except Exception:
        pass
    return None

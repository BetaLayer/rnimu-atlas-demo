"""Decode, validate, and normalize contributed photographs or local video uploads."""

from pathlib import Path
import hashlib
import json
import math
import subprocess
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_PIXELS = 35_000_000
IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_FILE = 48 * 1024 * 1024
MAX_VIDEO_SECONDS = 120
MAX_EDGE = 2200


class MediaError(ValueError):
    pass


def jpeg_frame(image, out):
    if image.width * image.height > MAX_PIXELS or min(image.size) < 48:
        raise MediaError(
            "Размер изображения должен быть от 48 пикселей по короткой стороне до 35 мегапикселей."
        )
    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands():
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    else:
        image = image.convert("RGB")
    image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    image.save(out, "JPEG", quality=94, subsampling=0)
    return list(image.size)


def video_frames(path, dest):
    # Local-only protocols and a container demuxer allow-list also cover nested media streams.
    demux = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm"]
    try:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                *demux,
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height:format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            timeout=9,
            check=True,
        )
        meta = json.loads(probe.stdout)
        stream = meta["streams"][0]
        duration = float(meta["format"]["duration"])
        if not (math.isfinite(duration) and 0 < duration <= MAX_VIDEO_SECONDS):
            raise MediaError("Допустим ролик длительностью до 120 секунд.")
        if int(stream["width"]) * int(stream["height"]) > MAX_PIXELS:
            raise MediaError("Слишком большое разрешение видео.")
        # Multiple timestamps from one clip are related views, not independent contributors.
        times = [0.0] if duration < 1 else [duration * f for f in (0.15, 0.5, 0.85)]
        frames = []
        for i, t in enumerate(times):
            out = dest / f"frame-{i}.jpg"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-y",
                    *demux,
                    "-threads",
                    "1",
                    "-ss",
                    f"{t:.4f}",
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-an",
                    "-sn",
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale=min({MAX_EDGE}\\,iw):min({MAX_EDGE}\\,ih):force_original_aspect_ratio=decrease:force_divisible_by=2",
                    "-map_metadata",
                    "-1",
                    "-threads",
                    "1",
                    "-q:v",
                    "2",
                    str(out),
                ],
                capture_output=True,
                timeout=18,
                check=True,
            )
            if out.is_file() and out.stat().st_size:
                with Image.open(out) as im:
                    dims = jpeg_frame(im, dest / "clean.jpg")
                (dest / "clean.jpg").replace(out)
                frames.append({"file": out.name, "timestamp": round(t, 4), "size": dims})
        if not frames:
            raise MediaError("Видео не содержит декодируемого кадра.")
        return frames
    except MediaError:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        subprocess.SubprocessError,
    ) as exc:
        raise MediaError(
            "Нужны JPEG, PNG, WebP или видео MP4, MOV, WebM с доступной видеодорожкой."
        ) from exc


def decode(path, dest):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as im:
                if im.format not in IMAGE_FORMATS or getattr(im, "is_animated", False):
                    raise MediaError(
                        "Поддерживаются неподвижные JPEG, PNG, WebP и короткие MP4, MOV, WebM."
                    )
                dims = jpeg_frame(im, dest / "frame-0.jpg")
                return "image", [{"file": "frame-0.jpg", "timestamp": 0, "size": dims}]
    except UnidentifiedImageError:
        return "video", video_frames(path, dest)
    except MediaError:
        raise
    except (
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        ValueError,
    ) as exc:
        raise MediaError("Файл изображения повреждён или слишком велик.") from exc


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

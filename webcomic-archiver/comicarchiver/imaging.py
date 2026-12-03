"""Looking at image files without changing them: hashes, format, integrity."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageFile, UnidentifiedImageError

Image.MAX_IMAGE_PIXELS = 400_000_000  # long-scroll comic pages are legitimately huge
ImageFile.LOAD_TRUNCATED_IMAGES = False

EXTENSIONS = {"PNG": "png", "JPEG": "jpg", "GIF": "gif", "WEBP": "webp", "BMP": "bmp", "TIFF": "tif", "MPO": "jpg"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".pnj", ".gifv"}


class BadImage(Exception):
    """The file is not a complete, decodable image."""


@dataclass
class ImageInfo:
    sha256: str
    bytes: int
    format: str
    width: int
    height: int
    frames: int
    phash: str
    has_alpha: bool

    @property
    def extension(self) -> str:
        return EXTENSIONS.get(self.format, self.format.lower())


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def dhash(image: Image.Image, size: int = 8) -> str:
    """Difference hash: stable under resizing/recompression, 64 bits as hex."""
    small = image.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    px = small.tobytes()  # mode L: one byte per pixel
    bits = 0
    for row in range(size):
        for col in range(size):
            left = px[row * (size + 1) + col]
            right = px[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:0{size * size // 4}x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def inspect(path: Path) -> ImageInfo:
    """Fully decode ``path`` (catching truncation) and describe it."""
    path = Path(path)
    try:
        with Image.open(path) as probe:
            probe.verify()
        with Image.open(path) as im:
            fmt = im.format or ""
            frames = getattr(im, "n_frames", 1) or 1
            im.seek(0)
            im.load()  # raises on truncated data
            width, height = im.size
            has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            if im.mode == "P":
                frame = im.convert("RGBA" if has_alpha else "RGB")
            else:
                frame = im
            if has_alpha:
                flat = Image.new("RGB", frame.size, (255, 255, 255))
                flat.paste(frame.convert("RGBA"), mask=frame.convert("RGBA").split()[-1])
                frame = flat
            phash = dhash(frame)
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, EOFError) as exc:
        raise BadImage(f"{path.name}: {exc}") from exc
    if width <= 0 or height <= 0:
        raise BadImage(f"{path.name}: empty image")
    return ImageInfo(
        sha256=sha256_file(path), bytes=path.stat().st_size, format=fmt, width=width, height=height,
        frames=frames, phash=phash, has_alpha=has_alpha,
    )

"""Scannability constraints and bounded raster-logo handling."""

from dataclasses import dataclass
from io import BytesIO
import re

from PIL import Image, ImageOps, UnidentifiedImageError


MAX_LOGO_BYTES = 2 * 1024 * 1024
COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


@dataclass(frozen=True)
class Style:
    foreground: str = "#142820"
    background: str = "#FFFFFF"
    resolution: int = 1024
    border: int = 4
    correction: str = "M"
    transparent: bool = False

    def validate(self) -> None:
        if not all(COLOR.fullmatch(color) for color in (self.foreground, self.background)):
            raise ValueError("Choose valid foreground and background colors.")
        light = luminance(self.background)
        dark = luminance(self.foreground)
        if light < 0.55 or (light + 0.05) / (dark + 0.05) < 7:
            raise ValueError("Choose a darker foreground and a lighter background for reliable scanning.")
        if not 256 <= self.resolution <= 4096 or not 4 <= self.border <= 16:
            raise ValueError("Use a 256–4096 px image and a border of 4–16 modules.")
        if self.correction not in {"L", "M", "Q", "H"}:
            raise ValueError("Choose a valid error correction level.")


def luminance(color: str) -> float:
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def load_logo(data: bytes) -> Image.Image:
    if not 0 < len(data) <= MAX_LOGO_BYTES:
        raise ValueError("Choose a logo of 2 MiB or less.")
    try:
        with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > 4_000_000 or getattr(image, "is_animated", False):
                raise ValueError("Choose a still logo of at most 4 megapixels.")
            image.verify()
        with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as image:
            cleaned = ImageOps.exif_transpose(image).convert("RGBA")
            cleaned.thumbnail((512, 512), Image.Resampling.LANCZOS)
            return cleaned
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("Choose a readable PNG, JPEG or WebP logo.") from None

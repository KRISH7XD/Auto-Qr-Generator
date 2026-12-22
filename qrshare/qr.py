"""Create a QR matrix and verify a rendered code with an independent decoder."""

from dataclasses import dataclass

from PIL import Image, ImageDraw
import qrcode
from qrcode.exceptions import DataOverflowError
from qrcode.util import pattern_position
import zxingcpp

from .customization import Style, load_logo
from .url_validation import validate_url


CORRECTION = {
    "L": qrcode.constants.ERROR_CORRECT_L,
    "M": qrcode.constants.ERROR_CORRECT_M,
    "Q": qrcode.constants.ERROR_CORRECT_Q,
    "H": qrcode.constants.ERROR_CORRECT_H,
}


@dataclass
class QRDesign:
    url: str
    style: Style
    correction: str
    module: int
    offset: int
    matrix: list[list[bool]]
    plate: tuple[int, int] | None = None
    logo: Image.Image | None = None

    def runs(self):
        """Yield pixel-aligned horizontal rectangles of dark modules."""
        left, end = (self.plate[0], sum(self.plate)) if self.plate else (0, 0)
        for y, row in enumerate(self.matrix):
            start = None
            for x, dark in enumerate([*row, False]):
                if left <= x < end and left <= y < end:
                    dark = False
                if dark and start is None:
                    start = x
                elif not dark and start is not None:
                    yield (self.offset + start * self.module, self.offset + y * self.module,
                           (x - start) * self.module, self.module)
                    start = None

    def plate_pixels(self) -> tuple[int, int] | None:
        if self.plate:
            return self.offset + self.plate[0] * self.module, self.plate[1] * self.module
        return None

    def raster(self) -> Image.Image:
        canvas = Image.new("RGBA", (self.style.resolution,) * 2,
                           (0, 0, 0, 0) if self.style.transparent else self.style.background)
        draw = ImageDraw.Draw(canvas)
        for x, y, w, h in self.runs():
            draw.rectangle((x, y, x + w - 1, y + h - 1), fill=self.style.foreground)
        plate = self.plate_pixels()
        if plate and self.logo:
            p, side = plate
            draw.rectangle((p, p, p + side - 1, p + side - 1), fill=self.style.background)
            canvas.alpha_composite(self.logo, (p + (side - self.logo.width) // 2,
                                               p + (side - self.logo.height) // 2))
        return canvas


def _make_symbol(payload: bytes, correction: str, has_logo: bool):
    code = qrcode.QRCode(version=3 if has_logo else None, error_correction=CORRECTION[correction], border=0)
    code.add_data(payload, optimize=15)
    code.make(fit=True)
    if not has_logo:
        return code, None
    while True:
        width = code.modules_count
        side = max(5, (int(width * 0.15) - 1) // 2 * 2 + 1)
        left = (width - side) // 2
        # Leave the alignment patterns untouched, including those near the center.
        if all(not left - 2 <= point < left + side + 2 for point in pattern_position(code.version)):
            return code, (left, side)
        if code.version == 40:
            raise ValueError("Remove the logo or shorten the link to leave space for QR alignment patterns.")
        code.version += 1
        code.make(fit=False)


def generate_qr(value: str, style: Style = Style(), logo_data: bytes | None = None) -> QRDesign:
    url = validate_url(value)
    style.validate()
    logo = load_logo(logo_data) if logo_data is not None else None
    correction = "H" if logo else style.correction
    try:
        payload = url.encode("utf-8")
        if len(payload) > 7089:
            raise DataOverflowError
        code, plate = _make_symbol(payload, correction, logo is not None)
    except DataOverflowError:
        raise ValueError("This link exceeds QR capacity at the selected correction level. For more capacity, try level L without a logo.") from None
    module = style.resolution // (code.modules_count + 2 * style.border)
    if module < 4:
        raise ValueError("Increase the image resolution to give the modules at least 4 pixels each.")
    offset = (style.resolution - code.modules_count * module) // 2
    if logo and plate:
        logo.thumbnail(((plate[1] - 2) * module,) * 2, Image.Resampling.LANCZOS)
    design = QRDesign(url, style, correction, module, offset, code.get_matrix(), plate, logo)
    # Decode at a moderate scale as well as maintaining exact integer modules in exports.
    image = design.raster()
    if image.width > 1152:
        image.thumbnail((1152, 1152), Image.Resampling.NEAREST)
    if style.transparent:
        backdrop = Image.new("RGBA", image.size, style.background)
        backdrop.alpha_composite(image)
        image = backdrop
    result = zxingcpp.read_barcode(image.convert("RGB"), formats=zxingcpp.BarcodeFormat.QRCode)
    if not result or result.bytes != payload:
        raise ValueError("This design could not be decoded. Try a larger resolution or remove the logo.")
    return design

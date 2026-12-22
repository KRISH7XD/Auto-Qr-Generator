"""Generate a raster PNG and vector SVG/PDF from the same design."""

from base64 import b64encode
from io import BytesIO
import re
import unicodedata

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .qr import QRDesign


def safe_stem(name: str) -> str:
    name = re.sub(r"\.(png|svg|pdf)$", "", name.strip(), flags=re.IGNORECASE)
    name = unicodedata.normalize("NFKC", name)
    name = re.sub(r"[^\w .-]", "_", name).strip(" .")[:100].rstrip(" .")
    if not name or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", name.split(".")[0], re.I):
        return "qr-code"
    return name


def png(design: QRDesign) -> bytes:
    result = BytesIO()
    design.raster().save(result, "PNG", dpi=(300, 300))
    return result.getvalue()


def svg(design: QRDesign) -> bytes:
    size = design.style.resolution
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
             f'viewBox="0 0 {size} {size}" role="img" aria-label="QR code">']
    if not design.style.transparent:
        parts.append(f'<rect width="{size}" height="{size}" fill="{design.style.background}"/>')
    path = "".join(f"M{x} {y}h{w}v{h}h-{w}Z" for x, y, w, h in design.runs())
    parts.append(f'<path fill="{design.style.foreground}" shape-rendering="crispEdges" d="{path}"/>')
    plate = design.plate_pixels()
    if plate and design.logo:
        p, side = plate
        logo = BytesIO()
        design.logo.save(logo, "PNG")
        encoded = b64encode(logo.getvalue()).decode("ascii")
        width, height = design.logo.size
        parts.append(f'<rect x="{p}" y="{p}" width="{side}" height="{side}" fill="{design.style.background}"/>')
        parts.append(f'<image x="{p + (side - width) // 2}" y="{p + (side - height) // 2}" '
                     f'width="{width}" height="{height}" href="data:image/png;base64,{encoded}"/>')
    parts.append("</svg>")
    return "".join(parts).encode("utf-8")


def pdf(design: QRDesign) -> bytes:
    result = BytesIO()
    side_points = 4 * 72
    size = design.style.resolution
    document = canvas.Canvas(result, pagesize=(side_points, side_points), pageCompression=1)
    document.setTitle("QR code")
    document.scale(side_points / size, side_points / size)
    document.setFillColor(design.style.background)
    if not design.style.transparent:
        document.rect(0, 0, size, size, fill=1, stroke=0)

    path = document.beginPath()
    for x, y, w, h in design.runs():
        path.rect(x, size - y - h, w, h)
    document.setFillColor(design.style.foreground)
    document.drawPath(path, stroke=0, fill=1)
    plate = design.plate_pixels()
    if plate and design.logo:
        p, side = plate
        document.setFillColor(design.style.background)
        document.rect(p, size - p - side, side, side, fill=1, stroke=0)
        width, height = design.logo.size
        document.drawImage(ImageReader(design.logo), p + (side - width) // 2,
                           size - p - (side - height) // 2 - height, width, height, mask="auto")
    document.showPage()
    document.save()
    return result.getvalue()

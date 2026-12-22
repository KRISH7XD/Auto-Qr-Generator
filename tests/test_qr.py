from io import BytesIO
import re
from xml.etree import ElementTree

from PIL import Image, ImageDraw
import pypdfium2
import pytest
import zxingcpp

from qrshare.customization import Style
from qrshare.exports import pdf, png, safe_stem, svg
from qrshare.qr import generate_qr
from qrshare.url_validation import validate_url


LINKS = [
    "https://drive.google.com/file/d/TestFile/view?usp=sharing&resourcekey=0-A%2B#anchor",
    "https://drive.google.com/drive/folders/TestFolder?usp=drive_link&resourcekey=keep",
    "https://docs.google.com/document/d/TestDoc/edit?tab=t.0",
    "https://1drv.ms/u/s!AbC?e=Fd81&authkey=%21case+exact",
    "https://www.dropbox.com/scl/fi/id/test.pdf?rlkey=KeepMe&dl=0",
    "https://team.sharepoint.com/:f:/s/Test/Shared%20Documents?e=x&web=1",
    "HTTPS://ExAmPlE.COM/path?q=a%2Fb&x=+&x=%2b#AbC",
    "http://[::1]:8000/file?a=b",
    "https://café.example/é?q=Δ",
    "https://example.com/?data=" + "01234ab_XY+" * 155 + "&token=abc%3D#Keep",
]


def decoded(image):
    result = zxingcpp.read_barcode(image.convert("RGB"), formats=zxingcpp.BarcodeFormat.QRCode)
    assert result is not None
    return result.bytes


@pytest.mark.parametrize("link", LINKS)
def test_exact_url_roundtrip(link):
    assert validate_url(link) == link
    assert decoded(Image.open(BytesIO(png(generate_qr(link))))) == link.encode()


@pytest.mark.parametrize("link", ["", "  ", "google.com/a", "//test.com", "https:///a", "http://-a.com",
                                  "http://a.com/b\nc", "http://a.com:abc", "http://a.com:65536",
                                  "http://a.com:", "http://999.999.999.999/", "http://[::1]bad",
                                  "https://a.com/%broken", "https://a.com/a b", "http://a.com\\path",
                                  "ftp://a.com", "javascript:alert(1)", "file:///etc/passwd"])
def test_reject_invalid_urls(link):
    with pytest.raises(ValueError):
        generate_qr(link)


def logo_bytes():
    image = Image.new("RGBA", (96, 72), (255, 255, 255, 0))
    ImageDraw.Draw(image).rounded_rectangle((9, 6, 85, 65), radius=8, fill="#B83042")
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


@pytest.mark.parametrize("transparent", [False, True])
def test_exports_decodable_with_custom_colors_and_logo(transparent):
    style = Style(foreground="#172B53", background="#FFF5E6", resolution=768, border=6, transparent=transparent)
    design = generate_qr(LINKS[0], style, logo_bytes())
    assert design.correction == "H"
    assert design.offset >= style.border * design.module
    image = Image.open(BytesIO(png(design)))
    assert image.size == (768, 768)
    assert image.getpixel((0, 0))[3] == (0 if transparent else 255)
    background = Image.new("RGBA", image.size, style.background)
    background.alpha_composite(image)
    assert decoded(background) == LINKS[0].encode()

    root = ElementTree.fromstring(svg(design))
    vector = Image.new("RGB", (768, 768), style.background)
    draw = ImageDraw.Draw(vector)
    path = root.find("{*}path")
    assert path is not None and path.get("fill") == style.foreground
    for x, y, w, h, closing in re.findall(r"M(\d+) (\d+)h(\d+)v(\d+)h-(\d+)Z", path.get("d")):
        assert w == closing
        x, y, w, h = map(int, (x, y, w, h))
        draw.rectangle((x, y, x + w - 1, y + h - 1), fill=style.foreground)
    assert decoded(vector) == LINKS[0].encode()

    with pypdfium2.PdfDocument(pdf(design)) as document:
        page = document[0]
        try:
            assert page.get_size() == (288, 288)
            bitmap = page.render(scale=3)
            try:
                assert decoded(bitmap.to_pil()) == LINKS[0].encode()
            finally:
                bitmap.close()
        finally:
            page.close()


def test_guardrails_and_filename():
    with pytest.raises(ValueError, match="darker foreground"):
        generate_qr(LINKS[0], Style(foreground="#BBBBBB"))
    with pytest.raises(ValueError, match="4 pixels"):
        generate_qr(LINKS[-1], Style(resolution=256))
    with pytest.raises(ValueError, match="QR capacity"):
        generate_qr("https://example.com/" + "a" * 4000)
    with pytest.raises(ValueError, match="readable PNG"):
        generate_qr(LINKS[0], logo_data=b"not an image")
    with pytest.raises(ValueError, match="2 MiB"):
        generate_qr(LINKS[0], logo_data=b"z" * (2 * 1024 ** 2 + 1))
    assert safe_stem("poster.svg") == "poster"
    assert safe_stem("../../friday.pdf") == "_.._friday"
    assert safe_stem("CON.png") == "qr-code"

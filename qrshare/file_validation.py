"""Validate shared files and provide safe browser response metadata."""

from dataclasses import dataclass
import re
from typing import BinaryIO
import unicodedata
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile, is_zipfile

import olefile
from PIL import Image


@dataclass(frozen=True)
class FileType:
    mime: str
    preview: str | None = None


TYPES = {
    "pdf": FileType("application/pdf", "document"),
    "docx": FileType("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "xlsx": FileType("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "pptx": FileType("application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    "doc": FileType("application/msword"),
    "xls": FileType("application/vnd.ms-excel"),
    "ppt": FileType("application/vnd.ms-powerpoint"),
    "png": FileType("image/png", "image"),
    "jpg": FileType("image/jpeg", "image"),
    "jpeg": FileType("image/jpeg", "image"),
    "gif": FileType("image/gif", "image"),
    "webp": FileType("image/webp", "image"),
    "avif": FileType("image/avif", "image"),
    "bmp": FileType("image/bmp", "image"),
    "mp3": FileType("audio/mpeg", "audio"),
    "wav": FileType("audio/wav", "audio"),
    "ogg": FileType("audio/ogg", "audio"),
    "flac": FileType("audio/flac", "audio"),
    "m4a": FileType("audio/mp4", "audio"),
    "mp4": FileType("video/mp4", "video"),
    "mov": FileType("video/quicktime", "video"),
    "webm": FileType("video/webm", "video"),
    "zip": FileType("application/zip"),
    "txt": FileType("text/plain; charset=utf-8", "document"),
    "csv": FileType("text/csv; charset=utf-8"),
    "md": FileType("text/plain; charset=utf-8", "document"),
}
IMAGE_FORMATS = {"jpg": "JPEG", "jpeg": "JPEG"}
OFFICE_PARTS = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
OFFICE_STREAMS = {"doc": ("WordDocument",), "xls": ("Workbook", "Book"), "ppt": ("PowerPoint Document",)}
MIME_PREVIEWS = {value.mime: value.preview for value in TYPES.values()}


def safe_filename(value: str) -> str:
    value = value.replace("\\", "/").rsplit("/", 1)[-1]
    value = "".join(c for c in value if unicodedata.category(c)[0] != "C")
    value = re.sub(r'[<>:"|?*]', "_", value).strip(" .")
    if not value:
        raise ValueError("Choose a file with a valid filename.")
    stem, sep, extension = value.rpartition(".")
    if not stem or not sep:
        raise ValueError("The filename must include a supported extension.")
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", stem.split(".")[0], re.I):
        stem = "_" + stem
    return stem[:160].rstrip(" .") + "." + extension[:20]


def display_name(value: str, original_name: str) -> str:
    label = "".join(c for c in value if unicodedata.category(c)[0] != "C").strip()
    return label[:160] or original_name


def disposition(name: str, attachment: bool) -> str:
    mode = "attachment" if attachment else "inline"
    fallback = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    fallback = re.sub(r"[^A-Za-z0-9 ._-]", "_", fallback)
    if not fallback or fallback.startswith("."):
        fallback = "file" + fallback
    return f'{mode}; filename="{fallback}"; filename*=UTF-8\'\'{quote(name, safe="")}'


def _validate_text(stream: BinaryIO) -> bool:
    import codecs

    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    for chunk in iter(lambda: stream.read(64 * 1024), b""):
        text = decoder.decode(chunk)
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
            return False
    decoder.decode(b"", final=True)
    return True


def validate_file(stream: BinaryIO, name: str) -> FileType:
    extension = name.rsplit(".", 1)[-1].lower()
    kind = TYPES.get(extension)
    if kind is None:
        raise ValueError("This file type is unsupported. Choose a document, image, media file, ZIP or text file.")
    head = stream.read(4096)
    stream.seek(0)
    try:
        if kind.preview == "image":
            image_format = IMAGE_FORMATS.get(extension, extension.upper())
            with Image.open(stream, formats=[image_format]) as image:
                valid = image.width * image.height <= 40_000_000
                image.verify()
        elif extension in OFFICE_PARTS or extension == "zip":
            # No archive extraction or evaluation. Reject ZIPs with unusually large directories.
            valid = False
            if is_zipfile(stream):
                with ZipFile(stream) as archive:
                    entries = archive.infolist()
                    valid = len(entries) <= 100_000
                    if extension in OFFICE_PARTS:
                        valid = valid and "[Content_Types].xml" in archive.namelist() and OFFICE_PARTS[extension] in archive.namelist()
        elif extension in OFFICE_STREAMS:
            with olefile.OleFileIO(stream) as office:
                valid = any(office.exists(marker) for marker in OFFICE_STREAMS[extension])
        elif extension in {"txt", "csv", "md"}:
            valid = _validate_text(stream)
        elif extension == "pdf":
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 4096))
            valid = head.startswith(b"%PDF-") and b"%%EOF" in stream.read(4096)
        elif extension in {"m4a", "mp4", "mov"}:
            valid = len(head) >= 16 and head[4:8] == b"ftyp" and 16 <= int.from_bytes(head[:4]) <= 4096
        else:
            valid = {
                "mp3": head.startswith(b"ID3") or (len(head) > 4 and head[0] == 255 and head[1] & 224 == 224),
                "wav": head[:4] in {b"RIFF", b"RF64"} and head[8:12] == b"WAVE",
                "ogg": head.startswith(b"OggS") and (b"OpusHead" in head or b"\x01vorbis" in head or b"FLAC" in head),
                "flac": head.startswith(b"fLaC"),
                "webm": head.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in head[:256],
            }[extension]
    except (ValueError, OSError, UnicodeError, SyntaxError, BadZipFile, Image.DecompressionBombError):
        valid = False
    finally:
        stream.seek(0)
    if not valid:
        raise ValueError("The file contents do not match its extension, or the file is unreadable.")
    return kind

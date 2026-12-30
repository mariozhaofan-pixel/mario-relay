"""Read small incoming text attachments without executing their contents.

The Weixin transport only gives Studio a file card and its downloaded bytes.
This module keeps the next step local and deterministic. It decodes a bounded
set of text formats, treats a ``.skill`` archive as a document bundle, and
returns redacted text for the model adapter to decide how to use.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath
import re
import zipfile
import xml.etree.ElementTree as ET

from knowledge.privacy import redact


_TEXT_SUFFIXES = frozenset({
    ".txt", ".md", ".markdown", ".json", ".csv", ".log", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".rst", ".xml", ".html", ".htm",
    ".skill", ".py", ".pyw", ".js", ".jsx", ".ts", ".tsx", ".java",
    ".kt", ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs",
    ".sh", ".bash", ".ps1", ".bat", ".cmd", ".sql", ".tex", ".diff",
    ".patch", ".srt", ".vtt", ".ass", ".sub", ".tsv",
})
_SKILL_SUFFIX = ".skill"
SUPPORTED_SUFFIXES = frozenset(_TEXT_SUFFIXES | {".docx", ".pdf"})
_BUNDLE_SUFFIXES = frozenset({
    ".txt", ".md", ".markdown", ".json", ".csv", ".log", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".rst", ".xml", ".html", ".htm",
    ".skill",
})
_DEFAULT_LIMIT = 12_000
MAX_RAW_BYTES = 8 * 1024 * 1024
_MAX_RAW_BYTES = MAX_RAW_BYTES
_MAX_MEMBER_BYTES = 2 * 1024 * 1024
_MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 128
_MAX_DOCUMENTS = 12
_SECRET_VALUE = re.compile(
    r"(?ix)"
    r"(?P<keyquote>[\"']?)(?P<key>\b(?:api[_ -]?(?:key|token)|auth(?:orization|[_ -]?token)?|access[_ -]?token|"
    r"refresh[_ -]?token|client[_ -]?secret|private[_ -]?key|secret|"
    r"password|passphrase|token|cookie)\b)(?P=keyquote)"
    r"(?P<gap>\s*[:=：]\s*)"
    r"(?P<valuequote>[\"']?)(?P<value>[^\"'\r\n,，;；}\]\)]{3,})(?P=valuequote)"
)
_STANDALONE_KEY = re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{12,}\b", re.I)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _result(status: str, *, text: str = "", entries: int = 0,
            redacted: bool = False) -> dict:
    return {
        "status": status,
        "text": text if status in {"read", "partial"} else "",
        "entries": int(entries),
        "redacted": bool(redacted),
    }


def _decode_text(data: bytes) -> str | None:
    """Decode supported Unicode encodings and reject binary-looking data."""
    if not data:
        return ""
    if data.startswith(b"\xef\xbb\xbf"):
        encodings = ("utf-8-sig",)
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8", "gb18030")
    value = None
    for encoding in encodings:
        try:
            value = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if value is None:
        return None
    value = value.lstrip("\ufeff")
    if not value:
        return ""
    controls = sum(1 for char in value if _CONTROL.fullmatch(char))
    printable = sum(1 for char in value if char.isprintable() or char in "\r\n\t")
    if "\x00" in value or controls > 0 or printable * 100 < len(value) * 86:
        return None
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _redact_document(value: str) -> tuple[str, bool]:
    """Apply the project redactor plus document-only credential patterns."""
    safe = redact(value)
    changed = safe != value

    def replace_secret(match: re.Match[str]) -> str:
        nonlocal changed
        changed = True
        key_quote = match.group("keyquote")
        value_quote = match.group("valuequote")
        return (f"{key_quote}{match.group('key')}{key_quote}"
                f"{match.group('gap')}{value_quote}[secret]{value_quote}")

    safe = _SECRET_VALUE.sub(replace_secret, safe)
    safe, count = _STANDALONE_KEY.subn("[secret]", safe)
    changed = changed or count > 0
    return safe, changed


def _suffix(name: str) -> str:
    return PurePosixPath(str(name).replace("\\", "/")).suffix.casefold()


def _archive_name(name: str) -> str:
    return PurePosixPath(str(name).replace("\\", "/")).name


def _archive_candidates(infos: list[zipfile.ZipInfo]) -> list[zipfile.ZipInfo]:
    def priority(info: zipfile.ZipInfo) -> tuple[int, str]:
        base = _archive_name(info.filename).casefold()
        if base == "skill.md":
            return (0, info.filename.casefold())
        if base in {"readme.md", "readme.txt"}:
            return (1, info.filename.casefold())
        return (2, info.filename.casefold())

    return sorted(
        (info for info in infos
         if not info.is_dir() and _suffix(info.filename) in _BUNDLE_SUFFIXES),
        key=priority,
    )


def _read_skill_archive(data: bytes, limit: int) -> dict:
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except (OSError, ValueError, zipfile.BadZipFile):
        return _result("unreadable")
    try:
        with archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ARCHIVE_ENTRIES:
                return _result("too_large")
            declared = sum(max(0, int(info.file_size)) for info in infos)
            if declared > _MAX_ARCHIVE_BYTES:
                return _result("too_large")
            candidates = _archive_candidates(infos)
            if not candidates:
                return _result("unreadable")
            parts: list[str] = []
            entries = 0
            partial = len(candidates) > _MAX_DOCUMENTS
            for info in candidates[:_MAX_DOCUMENTS]:
                if info.file_size > _MAX_MEMBER_BYTES or info.flag_bits & 0x1:
                    partial = True
                    continue
                try:
                    raw = archive.read(info)
                except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
                    partial = True
                    continue
                if len(raw) > _MAX_MEMBER_BYTES:
                    partial = True
                    continue
                text = _decode_text(raw)
                if text is None:
                    partial = True
                    continue
                entries += 1
                parts.append(f"## {_archive_name(info.filename)}\n{text}")
            if not parts:
                return _result("too_large" if partial else "unreadable")
            combined = "\n\n".join(parts)
            safe, was_redacted = _redact_document(combined)
            if len(safe) > limit:
                return _result("partial", text=safe[:limit], entries=entries,
                               redacted=was_redacted)
            return _result("partial" if partial else "read", text=safe,
                           entries=entries, redacted=was_redacted)
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile,
            zipfile.LargeZipFile):
        return _result("unreadable")


def _xml_local_name(tag: object) -> str:
    value = str(tag)
    return value.rsplit("}", 1)[-1]


def _docx_paragraph(element: ET.Element) -> str:
    chunks: list[str] = []
    for node in element.iter():
        kind = _xml_local_name(node.tag)
        if kind == "t":
            chunks.append(node.text or "")
        elif kind == "tab":
            chunks.append("\t")
        elif kind in {"br", "cr"}:
            chunks.append("\n")
    return "".join(chunks)


def _read_docx(data: bytes, limit: int) -> dict:
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except (OSError, ValueError, zipfile.BadZipFile):
        return _result("unreadable")
    try:
        with archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ARCHIVE_ENTRIES:
                return _result("too_large")
            declared = sum(max(0, int(info.file_size)) for info in infos)
            if declared > _MAX_ARCHIVE_BYTES:
                return _result("too_large")
            info = next((item for item in infos
                         if item.filename.replace("\\", "/").casefold()
                         == "word/document.xml"), None)
            if info is None or info.file_size > _MAX_MEMBER_BYTES or info.flag_bits & 0x1:
                return _result("unreadable")
            raw = archive.read(info)
            if len(raw) > _MAX_MEMBER_BYTES:
                return _result("too_large")
        root = ET.fromstring(raw)
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile,
            zipfile.LargeZipFile, ET.ParseError):
        return _result("unreadable")
    paragraphs = [_docx_paragraph(node) for node in root.iter()
                  if _xml_local_name(node.tag) == "p"]
    text = "\n".join(paragraphs).strip("\n")
    if not text:
        return _result("unreadable")
    safe, was_redacted = _redact_document(text)
    if len(safe) > limit:
        return _result("partial", text=safe[:limit], entries=1,
                       redacted=was_redacted)
    return _result("read", text=safe, entries=1, redacted=was_redacted)


def _read_pdf(data: bytes, limit: int) -> dict:
    """Use an already-installed PDF reader, without writing or executing data."""
    try:
        import fitz  # type: ignore
    except ImportError:
        fitz = None
    if fitz is not None:
        document = None
        try:
            document = fitz.open(stream=data, filetype="pdf")
            pages = [page.get_text("text") for page in document]
        except Exception:
            return _result("unreadable")
        finally:
            if document is not None:
                document.close()
    else:
        try:
            from pypdf import PdfReader  # type: ignore
        except ImportError:
            return _result("unsupported")
        try:
            pages = [page.extract_text() or "" for page in PdfReader(BytesIO(data), strict=False).pages]
        except Exception:
            return _result("unreadable")
    text = "\n\n".join(page.replace("\r\n", "\n").replace("\r", "\n")
                         for page in pages if page)
    if not text:
        return _result("unreadable")
    safe, was_redacted = _redact_document(text)
    entries = sum(bool(page) for page in pages)
    if len(safe) > limit:
        return _result("partial", text=safe[:limit], entries=entries,
                       redacted=was_redacted)
    return _result("read", text=safe, entries=entries, redacted=was_redacted)


def extract_document(name: str, data: bytes, *, limit: int = _DEFAULT_LIMIT) -> dict:
    """Extract bounded local text from a Weixin document attachment.

    The return shape is stable so callers can pass it through a message route
    without exposing the original bytes or an archive member's path.
    """
    if not isinstance(name, str) or not name.strip():
        return _result("unsupported")
    try:
        limit = int(limit)
    except (TypeError, ValueError, OverflowError):
        limit = _DEFAULT_LIMIT
    limit = max(1, min(limit, _MAX_ARCHIVE_BYTES))
    if isinstance(data, memoryview):
        data = data.tobytes()
    elif isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes):
        return _result("unreadable")
    if len(data) > MAX_RAW_BYTES:
        return _result("too_large")
    suffix = _suffix(name)
    if suffix not in SUPPORTED_SUFFIXES:
        return _result("unsupported")
    if suffix == ".docx":
        return _read_docx(data, limit)
    if suffix == ".pdf":
        return _read_pdf(data, limit)
    if suffix == _SKILL_SUFFIX:
        try:
            if zipfile.is_zipfile(BytesIO(data)):
                return _read_skill_archive(data, limit)
        except (OSError, ValueError, zipfile.BadZipFile):
            return _result("unreadable")
    text = _decode_text(data)
    if text is None:
        return _result("unreadable")
    safe, was_redacted = _redact_document(text)
    if len(safe) > limit:
        return _result("partial", text=safe[:limit], entries=1,
                       redacted=was_redacted)
    return _result("read", text=safe, entries=1, redacted=was_redacted)


__all__ = ["extract_document", "SUPPORTED_SUFFIXES", "MAX_RAW_BYTES"]

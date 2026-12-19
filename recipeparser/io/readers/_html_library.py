"""
_html_library.py — the helpers every zip-of-HTML library reader shares.

Recipe Keeper and Copy Me That each export a ZIP holding one ``recipes.html`` and the photos beside
it. This module owns what the two readers have in common: finding the export's root, reading the
file's head for format identification, a capped UTF-8 view of the member, the photo guards, the
streaming loop that frees each recipe's element once read, and the small element readers.
Format-specific names, sentences and field mapping stay in each reader.
"""
from __future__ import annotations

import codecs
import logging
import zipfile
import zlib
from pathlib import PurePosixPath
from typing import IO, Callable, Iterable, Iterator, List, Optional, Sequence
from urllib.parse import unquote

from lxml import etree

from recipeparser.io.readers._pictures import PictureBudget

log = logging.getLogger(__name__)

HTML_NAME = "recipes.html"
# How far into recipes.html a format marker must appear (Recipe Keeper import design 5.2).
_ZIP_SNIFF_BYTES = 65_536


def find_export_root(names: Iterable[str]) -> Optional[str]:
    """Where the export sits in the archive: ``""`` at the root, ``"Folder/"`` one folder down, else None.

    ``recipes.html`` is matched without regard to case. A root copy wins over a folder one;
    macOS resource forks (``__MACOSX/``) never count.
    """
    folders = []
    for name in names:
        if name.startswith("__MACOSX/"):
            continue
        parts = name.split("/")
        if parts[-1].lower() != HTML_NAME:
            continue
        if len(parts) == 1:
            return ""
        if len(parts) == 2 and parts[0]:
            folders.append(parts[0] + "/")
    return folders[0] if len(folders) == 1 else None


def html_member(names: Sequence[str], root: str) -> str:
    """The ``recipes.html`` member under ``root``, matched without regard to case."""
    return next(n for n in names if n[len(root):].lower() == HTML_NAME and n.startswith(root))


def export_head(zf: zipfile.ZipFile) -> Optional[bytes]:
    """The first 64 KB of the root's ``recipes.html``, or None when the archive has no export root."""
    names = zf.namelist()
    root = find_export_root(names)
    if root is None:
        return None
    with zf.open(html_member(names, root)) as fh:
        return fh.read(_ZIP_SNIFF_BYTES)


class CappedUtf8:
    """A file-like read of one zip member that refuses to go past ``limit`` bytes.

    Bytes that are not UTF-8 become replacement characters here, so the parser always sees
    clean UTF-8 (design §5.4); the count is of the member's own bytes. Going past the limit
    raises what ``too_large()`` returns.
    """

    def __init__(self, fh: IO[bytes], limit: int, too_large: Callable[[], Exception]) -> None:
        self._fh = fh
        self._limit = limit
        self._too_large = too_large
        self._read = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._done = False

    def read(self, size: int = -1) -> bytes:
        if self._done:
            return b""
        data = self._fh.read(size if size and size > 0 else 1 << 16)
        self._read += len(data)
        if self._read > self._limit:
            raise self._too_large()
        if not data:
            self._done = True
            return self._decoder.decode(b"", final=True).encode("utf-8")
        return self._decoder.decode(data).encode("utf-8")


def classes(el) -> List[str]:
    return (el.get("class") or "").split()


def element_text(el) -> str:
    """An element's visible text, whitespace collapsed."""
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def first(el, xpath: str):
    found = el.xpath(xpath)
    return found[0] if found else None


def _is_inside(src: str) -> bool:
    """True when ``src`` names a path inside the export: no backslash, drive colon, leading slash or ``..``."""
    if not src or "\\" in src or ":" in src or src.startswith("/"):
        return False
    return ".." not in PurePosixPath(src).parts


def archive_member(root: str, src: Optional[str], names: set) -> Optional[str]:
    """The archive member a photo ``src`` names, only when it is a member inside the export.

    The exact name is tried first. Failing that, the name is tried once more percent-decoded and with
    a leading ``./`` removed; the safety refusals apply to the decoded name too.
    """
    if not src or not _is_inside(src):
        return None
    member = root + src
    if member in names:
        return member
    decoded = unquote(src)
    if decoded.startswith("./"):
        decoded = decoded[2:]
    if decoded == src or not _is_inside(decoded):
        return None
    member = root + decoded
    return member if member in names else None


def photo_member(root: str, src: Optional[str], names: set, label: str, reader: str) -> Optional[str]:
    """``archive_member`` for a recipe's photo; a non-empty ``src`` that finds no member is logged."""
    src = (src or "").strip()
    member = archive_member(root, src, names)
    if src and member is None:
        log.warning("%s: photo %r of %r is not in the archive — continuing without it.", reader, src, label)
    return member


def read_photo(
    zf: zipfile.ZipFile, member: Optional[str], label: str, budget: PictureBudget, cap: int, reader: str,
) -> Optional[bytes]:
    """The main photo's bytes; one too big, over budget or unreadable is dropped, never the recipe."""
    if member is None:
        return None
    info = zf.getinfo(member)
    if info.file_size > cap:
        log.warning("%s: photo of %r is over %d bytes — continuing without it.", reader, label, cap)
        return None
    try:
        with zf.open(info) as fh:
            data = fh.read(cap + 1)
    except (zipfile.BadZipFile, zlib.error, RuntimeError, EOFError, OSError, NotImplementedError) as exc:
        # corrupt, encrypted, truncated or an unsupported compression: the photo is lost, not the recipe
        log.warning("%s: could not read the photo of %r: %s", reader, label, exc)
        return None
    if not data or len(data) > cap or not budget.admit(len(data), label):
        return None
    return data


def iter_blocks(fh, class_name: str) -> Iterator[etree._Element]:
    """Each ``div`` whose class list holds ``class_name``, parsed as the file streams in.

    When the generator resumes, it frees that element and its earlier siblings, so a large
    library is never held as one tree.
    """
    events = etree.iterparse(fh, events=("end",), tag="div", html=True, encoding="utf-8")
    for _event, el in events:
        if class_name not in classes(el):
            continue
        yield el
        # Free the recipe just read and any siblings before it.
        el.clear()
        parent = el.getparent()
        if parent is not None:
            while el.getprevious() is not None:
                del parent[0]
            parent.remove(el)

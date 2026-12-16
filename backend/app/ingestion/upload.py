"""Extract legacy SQL scripts from an upload (single file or ZIP), safely.

Pure functions, no web or DB imports, so they are easy to unit test.

Safety rules (uploads are untrusted):
  * only known SQL/PL-SQL extensions are accepted;
  * ZIP entries with absolute paths or '..' are rejected (path traversal);
  * total extracted size is capped, and entries are read with a hard limit,
    so a ZIP bomb cannot exhaust memory;
  * an empty script (no bytes, a byte-order mark alone, or only whitespace) is refused, and a ZIP
    holding one is refused whole: re-uploading a path replaces its content, so an empty file
    must never get as far as the save (QA 7 Dec, #7);
  * every path must be one a run can use (R2, 15 Dec): at most MAX_PATH_CHARS characters (the run
    contract's limit for a source name) and no control characters, so a file is never accepted
    here and then refused by every run of its project;
  * a script saved as UTF-16 or UTF-32 (with its byte-order mark) is read as such; a file still
    holding a NUL character is refused as binary (the database cannot store one);
  * a ZIP entry that cannot be read (encrypted, damaged, or compressed in a way Python cannot read)
    is refused with its name, never a server error; a ZIP with more than MAX_ZIP_ENTRIES entries, or
    an upload with more than MAX_FILES scripts, is refused before anything is saved.
"""

from __future__ import annotations

import codecs
import hashlib
import io
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import PurePosixPath

ALLOWED_EXTENSIONS = {
    ".sql", ".pls", ".plsql", ".pks", ".pkb", ".prc", ".fnc", ".trg", ".vw", ".tab", ".seq",
}


#: The run contract's limit for a source name (contracts.pipeline.SourceFile.name).
MAX_PATH_CHARS = 255
#: Scripts in one upload (all its files and ZIPs together).
MAX_FILES = 1_000
#: Entries of any kind in one ZIP (folders and ignored files included), checked before reading any.
MAX_ZIP_ENTRIES = 10_000


class UploadError(ValueError):
    """The upload is not acceptable; message is safe to show the user."""


@dataclass(frozen=True)
class ExtractedFile:
    path: str
    content: str
    size_bytes: int
    sha256: str


def extract_files(filename: str, data: bytes, max_total_bytes: int) -> list[ExtractedFile]:
    name = PurePosixPath(filename.replace("\\", "/")).name
    if not name:
        raise UploadError("File has no name.")

    if name.lower().endswith(".zip"):
        return _extract_zip(data, max_total_bytes)

    _check_extension(name)
    _check_path(name)
    if len(data) > max_total_bytes:
        raise UploadError(f"{name} is larger than the {max_total_bytes // 1_048_576} MB limit.")
    file = _make_file(name, data)
    if _is_empty(file):
        raise UploadError(f"{name} is empty: there is nothing to migrate.")
    return [file]


def _declared_entries(data: bytes) -> int | None:
    """The entry count a ZIP declares in its end-of-central-directory record, read without parsing the
    directory (zipfile.ZipFile builds an object per entry first: about 6 s and 100 MB for 180,000
    empty entries in 15 MB). None if there is no such record (zipfile then says it is not a ZIP).
    0xFFFF means ZIP64, which only a ZIP of over 65,535 entries or 4 GB needs: reported as such."""
    # The record is 22 bytes plus a comment of at most 65,535 bytes, at the very end. The comment may
    # itself contain the signature, so a candidate counts only if its comment length ends the file.
    start, end = max(0, len(data) - 22 - 65_535), len(data)
    while (at := data.rfind(b"PK\x05\x06", start, end)) >= 0:
        if at + 22 <= len(data) and at + 22 + int.from_bytes(data[at + 20:at + 22], "little") == len(data):
            disk = int.from_bytes(data[at + 8:at + 10], "little")
            return max(disk, int.from_bytes(data[at + 10:at + 12], "little"))
        end = at + 3                          # look further back (rfind's end is exclusive of the match)
    return None


def _extract_zip(data: bytes, max_total_bytes: int) -> list[ExtractedFile]:
    declared = _declared_entries(data)
    if declared is not None and declared > MAX_ZIP_ENTRIES:
        raise UploadError(f"The ZIP has more than {MAX_ZIP_ENTRIES:,} entries. Upload it in smaller parts.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise UploadError("The ZIP file is corrupt or not a ZIP.") from exc

    files: list[ExtractedFile] = []
    empty: list[str] = []
    total = 0
    with archive:
        if len(archive.infolist()) > MAX_ZIP_ENTRIES:
            raise UploadError(f"The ZIP has more than {MAX_ZIP_ENTRIES:,} entries. Upload it in smaller parts.")
        for info in archive.infolist():
            if info.is_dir():
                continue
            path = _safe_member_path(info.filename)
            if path is None:
                continue  # hidden files, __MACOSX, etc.
            if PurePosixPath(path).suffix.lower() not in ALLOWED_EXTENSIONS:
                continue  # README.md, images, ... are ignored, not errors

            _check_path(path)
            if len(files) >= MAX_FILES:
                raise UploadError(f"The ZIP holds more than {MAX_FILES:,} SQL files. Upload it in smaller parts.")
            remaining = max_total_bytes - total
            try:
                with archive.open(info) as member:
                    raw = member.read(remaining + 1)
            except (RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
                # RuntimeError: encrypted; NotImplementedError: compression method; BadZipFile: bad CRC
                # or header; zlib.error / EOFError: damaged data. Never a server error.
                raise UploadError(f"{path} in the ZIP cannot be read (it is encrypted, damaged, or compressed "
                                  "in a way that is not supported). Nothing was saved.") from exc
            if len(raw) > remaining:
                raise UploadError(
                    f"ZIP contents exceed the {max_total_bytes // 1_048_576} MB limit."
                )
            total += len(raw)
            file = _make_file(path, raw)
            if _is_empty(file):
                empty.append(path)
            files.append(file)

    if empty:
        raise UploadError(f"The ZIP contains empty SQL files: {', '.join(empty)}. Nothing was saved.")
    if not files:
        raise UploadError(
            "The ZIP contains no SQL files. Accepted: " + ", ".join(sorted(ALLOWED_EXTENSIONS))
        )
    return files


def _safe_member_path(raw_name: str) -> str | None:
    p = PurePosixPath(raw_name.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts:
        raise UploadError(f"Unsafe path inside ZIP: {raw_name}")
    if any(part.startswith(".") or part == "__MACOSX" for part in p.parts):
        return None
    return str(p)


def _check_path(path: str) -> None:
    """A path every run of the project can use (the run contract's rules for a source name)."""
    if len(path) > MAX_PATH_CHARS:
        raise UploadError(f"{path[:60]}...: the path is longer than {MAX_PATH_CHARS} characters. "
                          "Shorten it (or its folders) and upload again.")
    if any(ord(c) < 32 or ord(c) == 127 for c in path):
        shown = "".join(c if ord(c) >= 32 and ord(c) != 127 else "?" for c in path)
        raise UploadError(f"{shown}: the path contains a control character (a line break, tab or similar). "
                          "Rename the file and upload again.")


def _check_extension(name: str) -> None:
    if PurePosixPath(name).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise UploadError(
            f"{name}: unsupported file type. Upload SQL scripts or a ZIP of them "
            f"({', '.join(sorted(ALLOWED_EXTENSIONS))})."
        )


def _make_file(path: str, raw: bytes) -> ExtractedFile:
    content = _decode(raw)
    if "\0" in content:
        raise UploadError(f"{path} looks like a binary file (it contains NUL characters), not a SQL script. "
                          "If it is a script, save it as UTF-8 text and upload it again.")
    return ExtractedFile(
        path=path,
        content=content,
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def _is_empty(file: ExtractedFile) -> bool:
    """No bytes, a UTF-8 byte-order mark alone, or only whitespace. A script holding only comments
    is not empty: it may be a deliberate header, and is accepted."""
    return not file.content.strip()


def _decode(raw: bytes) -> str:
    """Legacy scripts are often not UTF-8. A UTF-32 or UTF-16 byte-order mark is read as that (SQL
    Developer and SSMS on Windows save UTF-16); otherwise UTF-8 (with BOM), falling back to Windows-1252."""
    for boms, codec in (((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE), "utf-32"),
                        ((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE), "utf-16")):
        if raw.startswith(boms):
            try:
                return raw.decode(codec)
            except UnicodeDecodeError:
                break                       # a lone BOM-like start: fall through to the usual reading
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")

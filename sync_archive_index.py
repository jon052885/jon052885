#!/usr/bin/env python3
"""Create a reviewable metadata index from local Code Ararh archives."""

from __future__ import annotations

import argparse
import hashlib
import html
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

BEGIN_MARKER = "<!-- BEGIN CODE ARARH ARCHIVE INDEX -->"
END_MARKER = "<!-- END CODE ARARH ARCHIVE INDEX -->"
ARCHIVE_NAME_RE = re.compile(r"^(\d{8}_\d{6})_")


class SyncError(Exception):
    """Raised when input or destination files are not safe to process."""


@dataclass(frozen=True)
class ArchiveEntry:
    filename: str
    url: str
    title: str
    archived_at: str
    sha256: str


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as archive:
        for chunk in iter(lambda: archive.read(128 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_entry(path: Path) -> ArchiveEntry:
    if path.is_symlink() or not path.is_file():
        raise SyncError(f"Archive is not a regular file: {path.name}")

    try:
        with path.open("r", encoding="utf-8") as archive:
            url_line = archive.readline().strip()
            title_line = archive.readline().strip()
    except (OSError, UnicodeError) as exc:
        raise SyncError(f"Cannot read archive {path.name}: {exc}") from exc

    if not url_line.startswith("URL:") or not title_line.startswith("Title:"):
        raise SyncError(f"Unexpected archive header in {path.name}; expected URL and Title lines")

    url = url_line.partition(":")[2].strip()
    title = title_line.partition(":")[2].strip()
    parsed_url = urlsplit(url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc or any(c.isspace() for c in url):
        raise SyncError(f"Invalid HTTP(S) source URL in {path.name}")
    if not title:
        raise SyncError(f"Missing title in {path.name}")

    match = ARCHIVE_NAME_RE.match(path.name)
    archived_at = "not recorded"
    if match:
        try:
            archived_at = datetime.strptime(match.group(1), "%Y%m%d_%H%M%S").strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass

    return ArchiveEntry(
        filename=path.name,
        url=url,
        title=title,
        archived_at=archived_at,
        sha256=_sha256_file(path),
    )


def collect_entries(archive_dir: Path) -> List[ArchiveEntry]:
    if not archive_dir.is_dir():
        raise SyncError(f"Archive directory not found: {archive_dir}")

    files = sorted(path for path in archive_dir.glob("*.txt") if path.is_file() or path.is_symlink())
    if not files:
        raise SyncError(f"No .txt archives found in {archive_dir}; nothing was written")

    unique = {}
    for path in files:
        entry = _read_entry(path)
        unique.setdefault((entry.url, entry.sha256), entry)
    return sorted(unique.values(), key=lambda entry: (entry.archived_at, entry.filename, entry.url))


def _escape_text(value: str) -> str:
    return html.escape(value.replace("\r", " ").replace("\n", " "), quote=False)


def _code_span(value: str) -> str:
    return "`" + value.replace("`", "%60").replace("\r", "").replace("\n", "") + "`"


def render_section(entries: Sequence[ArchiveEntry]) -> str:
    if not entries:
        raise SyncError("No valid archive entries to index")

    lines = [
        BEGIN_MARKER,
        "## Imported archive references",
        "",
        "This section contains metadata only. Article text is not copied. Review each source and its reuse rights before committing or sharing this file.",
        "",
    ]
    for entry in entries:
        lines.extend(
            [
                f"- **{_escape_text(entry.title)}**",
                f"  - Source URL: {_code_span(entry.url)}",
                f"  - Archive file: {_code_span(entry.filename)}",
                f"  - Filename timestamp: {_code_span(entry.archived_at)} (timezone not recorded)",
                f"  - SHA-256: {_code_span(entry.sha256)}",
            ]
        )
    lines.append(END_MARKER)
    return "\n".join(lines)


def merge_section(existing: Optional[str], section: str) -> str:
    if existing is None:
        header = (
            "# Memory Index\n\n"
            "This file is a human-reviewable index of local Code Ararh archives. "
            "It contains archive metadata, not article bodies or synchronized AI conversation memory.\n\n"
        )
        return header + section + "\n"

    begin_count = existing.count(BEGIN_MARKER)
    end_count = existing.count(END_MARKER)
    if begin_count == 0 and end_count == 0:
        return existing.rstrip() + "\n\n" + section + "\n"
    if begin_count != 1 or end_count != 1:
        raise SyncError("MEMORY.md has incomplete or duplicate archive index markers; refusing to overwrite it")

    begin = existing.index(BEGIN_MARKER)
    end = existing.index(END_MARKER)
    if end < begin:
        raise SyncError("MEMORY.md archive index markers are out of order; refusing to overwrite it")
    end += len(END_MARKER)
    return existing[:begin] + section + existing[end:]


def _validate_target(target_repo: Path) -> Path:
    if not target_repo.is_dir() or not (target_repo / ".git").exists():
        raise SyncError("Target must be a local Git checkout of Satoshi-main")
    instructions = target_repo / ".github" / "copilot-instructions.md"
    if not instructions.is_file():
        raise SyncError("Target is missing .github/copilot-instructions.md; refusing to write to the wrong repository")

    memory_file = target_repo / "MEMORY.md"
    if memory_file.is_symlink():
        raise SyncError("Target MEMORY.md is a symbolic link; refusing to overwrite it")
    return memory_file


def _write_atomic(path: Path, content: str) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=str(path.parent),
            prefix=".MEMORY.md.", delete=False
        ) as temporary:
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary_path = Path(temporary.name)
        os.replace(str(temporary_path), str(path))
    except OSError:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                pass
        raise


def sync_archive_index(archive_dir: Path, target_repo: Path) -> Tuple[Path, bool, int]:
    entries = collect_entries(archive_dir)
    memory_file = _validate_target(target_repo)
    section = render_section(entries)
    existing = memory_file.read_text(encoding="utf-8") if memory_file.exists() else None
    updated = merge_section(existing, section)
    if updated == existing:
        return memory_file, False, len(entries)
    _write_atomic(memory_file, updated)
    return memory_file, True, len(entries)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Index local Code Ararh archives in a reviewable Satoshi-main MEMORY.md file."
    )
    parser.add_argument(
        "--target",
        required=True,
        type=Path,
        help="path to a local Satoshi-main Git checkout",
    )
    args = parser.parse_args(argv)
    archive_dir = Path(__file__).resolve().parent / "archives"
    target_repo = args.target.expanduser().resolve()

    try:
        memory_file, changed, count = sync_archive_index(archive_dir, target_repo)
    except (OSError, SyncError) as exc:
        print(f"Archive sync failed: {exc}", file=sys.stderr)
        return 1

    if changed:
        print(f"Wrote {count} archive references to {memory_file}. Review it before committing.")
    else:
        print(f"{memory_file} already contains the current {count} archive references.")
    print("No article bodies were copied; no network access, Git push, or merge was performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Identify drafts, preview their diffs and prepare isolated test snapshots."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import os
import re
import shutil
import tempfile
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from typing import AsyncIterator, Iterator

DIFF_LIMIT = 20_000
TEXT_LIMIT = 2_000_000
_DRAFT = re.compile(r"^(.+)\.new(?:-(\d+))?(\.[^.]*)?$")


def draft_paths(target: Path) -> Iterator[Path]:
    """Keep the original name for new files and number collisions on drafts."""
    yield target
    stem, ext = os.path.splitext(target.name)
    for version in count(1):
        suffix = "" if version == 1 else f"-{version}"
        yield target.with_name(f"{stem}.new{suffix}{ext}")


def draft_origin(path: Path) -> tuple[Path, int] | None:
    match = _DRAFT.fullmatch(path.name)
    if not match:
        return None
    stem, version, ext = match.groups()
    origin = stem + (ext or "")
    if origin in (".", ".."):
        return None
    return path.with_name(origin), int(version or 1)


def proposal_diff(root: Path, target: str, candidate: str, content: bytes) -> str:
    """Compute a bounded preview of the actual proposed change at target."""
    old = "/dev/null" if target == candidate else target
    headers = f"--- {old}\n+++ {candidate}\n"
    if len(content) > TEXT_LIMIT:
        return headers + "Preview omitted (file exceeds 2 MB)\n"
    original = b""
    if target != candidate:
        try:
            with (root / target).open("rb") as src:
                original = src.read(TEXT_LIMIT + 1)
        except OSError as exc:
            return headers + f"Original unavailable for comparison: {exc}\n"
        if len(original) > TEXT_LIMIT:
            return headers + "Preview omitted (original exceeds 2 MB)\n"
    if original == content:
        return "" if target != candidate else headers + "New empty file\n"
    lines = difflib.unified_diff(
        original.decode("utf-8", errors="replace").splitlines(keepends=True),
        content.decode("utf-8", errors="replace").splitlines(keepends=True),
        fromfile=old,
        tofile=candidate,
    )
    diff = ""
    for line in lines:
        diff += line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        if len(diff) > DIFF_LIMIT:
            return diff[:DIFF_LIMIT] + "\n… (truncated)\n"
    return diff


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


_SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", ".tox", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".next", "target", "chroma_data",
}


def _build_snapshot(root: Path, dest: Path, candidates: dict[str, str]) -> dict[str, str]:
    """Copy project sources, overlay just this task's drafts at their target names."""
    # Don't copy drafts as separate files: test_foo.new.py can itself be
    # collected by pytest. Never follow links back into the user's checkout.
    excluded = set(candidates) | set(candidates.values())

    def skip(directory: str, names: list[str]) -> set[str]:
        ignored = set()
        for name in names:
            path = Path(directory) / name
            if path.is_symlink() or name == ".git" or (name in _SKIP_DIRS and path.is_dir()):
                ignored.add(name)
                continue
            if path == dest.parent or str(path.relative_to(root)) in excluded:
                ignored.add(name)
                continue
            draft = draft_origin(path)
            if draft and draft[0].is_file():
                ignored.add(name)
        return ignored

    shutil.copytree(root, dest, ignore=skip)
    versions = {}
    for target, candidate in candidates.items():
        original = root / target
        source = root / candidate
        out = dest / target
        if not out.resolve().is_relative_to(dest):
            raise ValueError(f"Invalid snapshot target: {target}")
        if not source.resolve().is_relative_to(root) or not source.is_file():
            raise ValueError(f"Candidate unavailable: {candidate}")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, out)
        if original.is_file():
            shutil.copymode(original, out)
        versions[target] = file_hash(out)
    return versions


@asynccontextmanager
async def review_workspace(
    root: Path, candidates: dict[str, str],
) -> AsyncIterator[tuple[Path, dict[str, str]]]:
    if not candidates:
        yield root, {}
        return

    temp = tempfile.TemporaryDirectory(prefix="codesentry-review-")
    dest = Path(temp.name).resolve() / "workspace"
    try:
        copying = asyncio.create_task(
            asyncio.to_thread(_build_snapshot, root.resolve(), dest, candidates)
        )
        try:
            versions = await asyncio.shield(copying)
        except asyncio.CancelledError:
            # A worker thread cannot be cancelled. Wait before removing its output.
            await asyncio.gather(copying, return_exceptions=True)
            raise
        yield dest, versions
    finally:
        await asyncio.to_thread(temp.cleanup)

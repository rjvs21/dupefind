"""Core duplicate-finding logic.

Files are compared in three increasingly expensive stages so most work is
skipped: group by size, then by a hash of the first 64 KiB, then by a full
SHA-256 hash.

Hard links (several names for one file) are treated as a single file: they
share storage, so they are never reported as duplicates of each other.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator, Sequence

CHUNK_SIZE = 1024 * 1024
PARTIAL_SIZE = 64 * 1024

# Folders that are never scanned when found *inside* a scanned folder, so files
# that were already moved to a Trash are not reported as duplicates again.
_TRASH_DIR_NAMES = {".Trash", ".Trashes", "$RECYCLE.BIN"}


@dataclass(frozen=True)
class DuplicateGroup:
    """A set of two or more files with identical content.

    `links[i]` lists any other names (hard links) of the file at `paths[i]`.
    """

    size: int
    paths: tuple
    links: tuple = ()

    @property
    def wasted(self) -> int:
        """Bytes that could be reclaimed by keeping only one copy."""
        return self.size * (len(self.paths) - 1)


@dataclass
class ScanStats:
    """Filled in by find_duplicates: what was scanned and where duplicates are."""

    roots: list = field(default_factory=list)  # one dict per folder: path, files, bytes, duplicates
    files: int = 0
    bytes: int = 0
    seconds: float = 0.0
    cross_folder_groups: int = 0  # groups with copies in more than one scanned folder


@dataclass(frozen=True)
class Outcome:
    """The result of removing one file name.

    kind says where it went: 'permanent', 'freedesktop', 'macos-trash',
    'windows-bin', 'recovery', or 'gone' (it had already vanished).
    """

    ok: bool
    kind: str = ""
    location: str = ""
    message: str = ""


def _matches(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in patterns)


def _skipped_dir(name: str, full: str, skip: set) -> bool:
    if name in _TRASH_DIR_NAMES or name.startswith(".Trash-"):
        return True
    return os.path.abspath(full) in skip


def iter_files(
    roots: Iterable[str],
    exclude: Sequence[str] = (),
    min_size: int = 1,
    skip: set | None = None,
) -> Iterator[tuple]:
    """Yield (path, size, inode_key) for regular files under roots.

    Symlinks are skipped. inode_key identifies the underlying file, so two
    hard links to the same file share a key.
    """
    skip = skip or set()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if not _matches(d, exclude) and not _skipped_dir(d, os.path.join(dirpath, d), skip)
            )
            for name in sorted(filenames):
                if _matches(name, exclude):
                    continue
                path = Path(dirpath) / name
                try:
                    if path.is_symlink():
                        continue
                    st = path.stat()
                except OSError:
                    continue
                if st.st_size < min_size:
                    continue
                yield path, st.st_size, (st.st_dev, st.st_ino)


def _hash(path: Path, limit: int | None = None) -> str:
    digest = hashlib.sha256()
    remaining = limit
    with open(path, "rb") as fh:
        while True:
            size = CHUNK_SIZE if remaining is None else min(CHUNK_SIZE, remaining)
            if size == 0:
                break
            chunk = fh.read(size)
            if not chunk:
                break
            digest.update(chunk)
            if remaining is not None:
                remaining -= len(chunk)
    return digest.hexdigest()


def _split(paths: list, key: Callable[[Path], str]) -> list:
    """Group paths by key(path), dropping singletons and unreadable files."""
    buckets = defaultdict(list)
    for path in paths:
        try:
            buckets[key(path)].append(path)
        except OSError:
            continue
    return [b for b in buckets.values() if len(b) > 1]


def find_duplicates(
    roots: Iterable[str],
    exclude: Sequence[str] = (),
    min_size: int = 1,
    stats: ScanStats | None = None,
    skip_dirs: Iterable = (),
) -> list:
    """Return duplicate groups, biggest reclaimable space first.

    All folders in `roots` are scanned together, so copies that live in
    different folders are found. If `stats` is given it is filled in.
    """
    started = time.monotonic()
    roots = list(roots)
    skip = {os.path.abspath(str(p)) for p in skip_dirs}
    if stats is not None:
        stats.roots = [{"path": str(r), "files": 0, "bytes": 0, "duplicates": 0} for r in roots]

    by_size = defaultdict(list)
    first_by_inode = {}
    links = defaultdict(list)
    seen_paths = set()
    root_of = {}

    for index, root in enumerate(roots):
        for path, size, key in iter_files([root], exclude, min_size, skip):
            if path in seen_paths:  # same path reached through overlapping roots
                continue
            seen_paths.add(path)
            root_of[path] = index
            if stats is not None:
                stats.files += 1
                stats.bytes += size
                stats.roots[index]["files"] += 1
                stats.roots[index]["bytes"] += size
            representative = first_by_inode.get(key)
            if representative is not None:  # another name for a file we already have
                links[representative].append(path)
                continue
            first_by_inode[key] = path
            by_size[size].append(path)

    groups = []
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        candidates = [paths]
        if size > PARTIAL_SIZE:
            candidates = _split(paths, lambda p: _hash(p, PARTIAL_SIZE))
        for candidate in candidates:
            for same in _split(candidate, _hash):
                aliases = tuple(tuple(links.get(p, ())) for p in same)
                groups.append(DuplicateGroup(size, tuple(same), aliases))

    groups.sort(key=lambda g: (-g.wasted, str(g.paths[0])))

    if stats is not None:
        for group in groups:
            for path in group.paths:
                stats.roots[root_of[path]]["duplicates"] += 1
            if len({root_of[p] for p in group.paths}) > 1:
                stats.cross_folder_groups += 1
        stats.seconds = time.monotonic() - started
    return groups


@dataclass(frozen=True)
class Deletion:
    """What to keep and what to remove for one duplicate group.

    `extras` holds every name to remove, including any hard-link names of the
    duplicate files, so the space is actually released.
    """

    keeper: Path
    extras: tuple
    size: int
    extra_files: int = 0

    @property
    def freed(self) -> int:
        """Bytes expected to be released (assumes no hard links outside the scan)."""
        return self.size * self.extra_files


def choose_keeper(paths: Sequence[Path], rule: str = "first") -> Path:
    """Pick the file to keep: 'first' (found first), 'oldest' or 'newest'.

    Ties, and files that can't be inspected, fall back to the earliest path.
    """
    if rule == "first":
        return paths[0]
    if rule not in ("oldest", "newest"):
        raise ValueError(f"unknown keep rule: {rule!r}")
    try:
        best = paths[0]
        best_time = best.stat().st_mtime
        for path in paths[1:]:
            mtime = path.stat().st_mtime
            if (mtime < best_time) if rule == "oldest" else (mtime > best_time):
                best, best_time = path, mtime
        return best
    except OSError:
        return paths[0]


def plan_deletions(groups: Iterable[DuplicateGroup], keep: str = "first") -> list:
    """Decide, for every group, which single file stays."""
    plan = []
    for group in groups:
        keeper = choose_keeper(group.paths, keep)
        aliases = group.links or ((),) * len(group.paths)
        extras = []
        extra_files = 0
        for path, names in zip(group.paths, aliases):
            if path == keeper:
                continue
            extras.append(path)
            extras.extend(names)
            extra_files += 1
        plan.append(Deletion(keeper, tuple(extras), group.size, extra_files))
    return plan


class PermanentRemover:
    """Deletes files for good (no Trash, no undo)."""

    def remove(self, paths: Sequence[Path]) -> Iterator[Outcome]:
        for path in paths:
            try:
                Path(path).unlink()
            except FileNotFoundError:
                yield Outcome(True, "gone")
            except OSError as exc:
                yield Outcome(False, message=str(exc))
            else:
                yield Outcome(True, "permanent")


def delete_duplicates(
    plan: Iterable[Deletion],
    on_delete: Callable | None = None,
    remover=None,
    batch_size: int = 50,
) -> tuple:
    """Remove the extra copies. Returns (removed_count, bytes_freed, errors).

    Nothing is trusted from the earlier scan. Right before a file is removed,
    the kept file is re-read, and the extra copy is re-read and compared with
    it byte for byte (via SHA-256). A file that is unreadable or no longer
    identical is skipped and reported, never removed. A name that has already
    vanished is simply skipped.

    `remover` decides how files are removed: anything with a `remove(paths)`
    method that yields one Outcome per path (default: permanent deletion).
    Removal happens in batches of `batch_size`. If given,
    on_delete(path, keeper, size, sha256, outcome) is called as soon as each
    file has been removed, so a caller can keep a record even if interrupted.

    Space counts as freed only once the last name of a file is removed.
    """
    remover = remover or PermanentRemover()
    removed = freed = 0
    errors = []
    pending = []  # (path, stat, item, digest)
    inode_state = {}  # (device, inode) -> [names the file has, names removed so far]

    def flush() -> None:
        nonlocal removed, freed
        if not pending:
            return
        batch = list(pending)
        pending.clear()
        seen = 0
        for (path, st, item, digest), outcome in zip(batch, remover.remove([e[0] for e in batch])):
            seen += 1
            if outcome.kind == "gone" and outcome.ok:
                continue
            if not outcome.ok:
                errors.append((path, outcome.message or "could not be removed"))
                continue
            removed += 1
            state = inode_state.setdefault((st.st_dev, st.st_ino), [st.st_nlink, 0])
            state[1] += 1
            if state[1] >= state[0]:
                freed += st.st_size
            if on_delete is not None:
                on_delete(path, item.keeper, st.st_size, digest, outcome)
        for path, _, _, _ in batch[seen:]:
            errors.append((path, "no result was reported, check whether it was removed"))

    for item in plan:
        try:
            if item.keeper.stat().st_size != item.size:
                errors.append((item.keeper, "kept file changed since scan, group skipped"))
                continue
            keeper_hash = _hash(item.keeper)
        except OSError as exc:
            errors.append((item.keeper, f"kept file unavailable, group skipped ({exc})"))
            continue
        verified = {}  # (device, inode) -> still identical to the kept file?
        for path in item.extras:
            try:
                st = path.stat()
                key = (st.st_dev, st.st_ino)
                if key not in verified:
                    verified[key] = st.st_size == item.size and _hash(path) == keeper_hash
                if not verified[key]:
                    errors.append((path, "no longer identical to the kept file, skipped"))
                    continue
            except FileNotFoundError:
                continue
            except OSError as exc:
                errors.append((path, str(exc)))
                continue
            pending.append((path, st, item, keeper_hash))
            if len(pending) >= batch_size:
                flush()
    flush()
    return removed, freed, errors

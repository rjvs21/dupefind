"""Find whole folders that are copies of each other, wherever they are nested.

Two folders match when everything inside them matches: the same relative names
and the same file contents. The names of the two folders themselves, and how
deep each one sits, don't matter.

A folder can also hold a stray copy of itself (Photos/ and Photos/Photos/).
Those two are never strictly equal, because the outer one has an extra
subfolder, so the outer folder is also compared with the nested copy left out.

Folders are compared twice: first by names and file sizes only, then by
content, so only files in folders that already look alike are ever read.
"""

from __future__ import annotations

import os
import stat
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Collection, Iterable, Sequence

from .core import ScanStats, _hash, _matches, _skipped_dir


@dataclass(frozen=True)
class FolderGroup:
    """Two or more folders with identical contents, the shallowest one first.

    `outer` lists those of `paths` that match only when the copy nested inside
    them is left out. `size` and `files` describe a single copy.
    """

    size: int
    files: int
    paths: tuple
    wasted: int  # bytes used by the copies beyond the first (hard links count once)
    outer: tuple = ()


@dataclass
class _Dir:
    path: Path
    root: int
    depth: int
    files: dict = field(default_factory=dict)  # name -> (size, inode key)
    other: dict = field(default_factory=dict)  # name -> comparison key (symlinks, unreadable entries)
    subdirs: dict = field(default_factory=dict)  # name -> id of the subfolder
    size: int = 0  # totals for the whole subtree
    count: int = 0
    entries: int = 0


def _scan(roots: list, exclude: Sequence[str], skip: set, stats: ScanStats) -> dict:
    """Read the folder trees. Returns {absolute path: _Dir}, parents before children."""
    dirs = {}
    # Outer folders first, so overlapping roots end up in one tree.
    for index in sorted(range(len(roots)), key=lambda i: len(os.path.abspath(roots[i]))):
        top = os.path.abspath(roots[index])
        if top in dirs:
            continue
        depths = {top: 0}
        for dirpath, dirnames, filenames in os.walk(roots[index]):
            here = os.path.abspath(dirpath)
            node = dirs[here] = _Dir(Path(dirpath), index, depths[here])
            descend = []
            for name in sorted(dirnames):
                full = os.path.join(here, name)
                if _matches(name, exclude) or _skipped_dir(name, full, skip):
                    continue
                if os.path.islink(full):
                    filenames.append(name)
                    continue
                descend.append(name)
                node.subdirs[name] = full
                depths[full] = node.depth + 1
            dirnames[:] = descend
            for name in filenames:
                if _matches(name, exclude):
                    continue
                full = os.path.join(here, name)
                try:
                    st = os.lstat(full)
                    if stat.S_ISREG(st.st_mode):
                        # some file systems report no inode number: then every path is its own file
                        node.files[name] = (st.st_size, (st.st_dev, st.st_ino or full))
                        stats.files += 1
                        stats.bytes += st.st_size
                        stats.roots[index]["files"] += 1
                        stats.roots[index]["bytes"] += st.st_size
                    elif stat.S_ISLNK(st.st_mode):
                        node.other[name] = ("link", os.readlink(full))
                    else:
                        node.other[name] = ("unknown", full)
                except OSError:
                    node.other[name] = ("unknown", full)

    for node in reversed(list(dirs.values())):
        children = [dirs[c] for c in node.subdirs.values() if c in dirs]
        node.size = sum(size for size, _ in node.files.values()) + sum(c.size for c in children)
        node.count = len(node.files) + sum(c.count for c in children)
        node.entries = (len(node.files) + len(node.other) + len(node.subdirs)
                        + sum(c.entries for c in children))
    return dirs


def _group(dirs: dict, file_key: Callable, min_size: int) -> list:
    """Group equal folders, comparing files by file_key(folder id, name).

    Returns lists of (folder id, left_out). left_out holds the subfolders that
    had to be ignored for the folder to match (its own nested copies).
    """
    ids = {}  # contents -> small number, so equal folders share a number
    signature = {}
    copies = {}  # folder -> [(signature, size, files)] a parent could match against
    members = defaultdict(list)

    for here in reversed(list(dirs)):  # children before parents
        node = dirs[here]
        entries = [(name, "file", file_key(here, name)) for name in node.files]
        entries += [(name, "other", key) for name, key in node.other.items()]
        for name, child in node.subdirs.items():
            # An unreadable subfolder was never visited: it can't match anything.
            entries.append((name, "dir", signature[child]) if child in signature else (name, "other", ("unknown", child)))
        entries.sort(key=lambda e: e[0])
        sig = signature[here] = ids.setdefault(tuple(entries), len(ids))
        if node.size >= min_size:
            members[sig].append((here, frozenset()))
        copies[here] = [(sig, node.size, node.count)]

        nested = defaultdict(set)
        for name, child in node.subdirs.items():
            for copy in copies.get(child, ()):
                nested[copy].add(name)
        for copy, names in nested.items():
            inner_sig, size, count = copy
            if not size:
                continue
            inside = [dirs[node.subdirs[n]] for n in names]
            if (node.size - sum(d.size for d in inside) != size
                    or node.count - sum(d.count for d in inside) != count):
                continue
            if ids.get(tuple(e for e in entries if e[0] not in names)) == inner_sig:
                if size >= min_size:
                    members[inner_sig].append((here, frozenset(node.subdirs[n] for n in names)))
                copies[here].append(copy)
                break
        if len(entries) == 1 and node.subdirs:  # only wraps one subfolder: look through it
            copies[here] += copies.get(next(iter(node.subdirs.values())), [])

    return [group for group in members.values() if len(group) > 1]


def _walk(dirs: dict, start: str, left_out: Collection = frozenset()) -> Iterable:
    pending = [start]
    while pending:
        here = pending.pop()
        yield here
        pending += [c for c in dirs[here].subdirs.values() if c in dirs and c not in left_out]


def _inside(path: str, folders: set) -> bool:
    """Is path one of folders, or somewhere below one?"""
    while path not in folders:
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent
    return True


def find_duplicate_folders(
    roots: Iterable[str],
    exclude: Sequence[str] = (),
    min_size: int = 1,
    stats: ScanStats | None = None,
    skip_dirs: Iterable = (),
) -> list:
    """Return groups of identical folders, biggest reclaimable space first.

    `min_size` applies to a folder's total size; small files are always
    compared. Anything that can't be read makes the folders around it count as
    different. Subfolders of a copy that is already reported are not repeated.
    """
    started = time.monotonic()
    roots = [str(r) for r in roots]
    stats = stats if stats is not None else ScanStats()
    stats.roots = [{"path": r, "files": 0, "bytes": 0, "duplicates": 0} for r in roots]
    dirs = _scan(roots, exclude, {os.path.abspath(str(p)) for p in skip_dirs}, stats)

    # Read only the files in folders whose names and sizes already match.
    keys = {}
    by_inode = {}
    done = set()
    for group in _group(dirs, lambda here, name: dirs[here].files[name][0], min_size):
        for start, _ in group:
            for here in _walk(dirs, start, done):
                if here in done:
                    continue
                done.add(here)
                for name, (_, inode) in dirs[here].files.items():
                    try:
                        if inode not in by_inode:
                            by_inode[inode] = _hash(Path(here, name))
                        keys[here, name] = by_inode[inode]
                    except OSError:
                        pass  # no key: never equal to anything

    groups = _group(dirs, lambda here, name: keys.get((here, name), ("unread", here, name)), min_size)

    def contents(member: tuple) -> dict:
        return {inode: size for here in _walk(dirs, *member) for size, inode in dirs[here].files.values()}

    def totals(group: list) -> tuple:
        start, left_out = group[0]
        node = dirs[start]
        inside = [dirs[c] for c in left_out]
        return (node.size - sum(d.size for d in inside), node.count - sum(d.count for d in inside),
                node.entries - sum(d.entries + 1 for d in inside))

    # Parents before their subfolders, so parts of a reported copy can be dropped.
    result = []
    redundant = set()
    for (size, count, _), group in sorted(((totals(g), g) for g in groups), key=lambda x: (-x[0][0], -x[0][2])):
        group = [m for m in group if not _inside(m[0], redundant)]
        if len(group) < 2:
            continue
        group.sort(key=lambda m: (dirs[m[0]].root, dirs[m[0]].depth, m[0]))
        first = contents(group[0])
        storage = dict(first)
        for member in group[1:]:
            storage.update(contents(member))
        wasted = sum(storage.values()) - sum(first.values())
        if size and not wasted:  # hard links to the same files: no space to gain
            continue
        redundant.update(here for here, _ in group[1:])
        result.append(FolderGroup(
            size, count, tuple(dirs[here].path for here, _ in group), wasted,
            tuple(dirs[here].path for here, left_out in group if left_out),
        ))
        for here, _ in group:
            stats.roots[dirs[here].root]["duplicates"] += 1
        if len({dirs[here].root for here, _ in group}) > 1:
            stats.cross_folder_groups += 1

    result.sort(key=lambda g: (-g.wasted, str(g.paths[0])))
    stats.seconds = time.monotonic() - started
    return result

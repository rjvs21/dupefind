"""Sending files to the Trash, and getting them back.

Each operating system has its own Trash, so there is one method per system:

* Linux and other Unix: the freedesktop.org Trash (what file managers use).
* macOS: the Finder Trash, via Apple's own file API.
* Windows: the Recycle Bin.

If the real Trash can't be used for a file, it is moved to dupefind's own
recovery folder instead. A file is never deleted permanently as a fallback.

Set DUPEFIND_TRASH_BACKEND to freedesktop, macos, windows or recovery to force
one method (used by the tests).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterator, Sequence
from urllib.parse import quote

from .core import Outcome
from .log import log_path

KIND_LABELS = {
    "freedesktop": "Trash",
    "macos-trash": "Trash",
    "windows-bin": "Recycle Bin",
    "recovery": "dupefind recovery folder",
    "permanent": "deleted permanently",
}


def data_dir() -> Path:
    """Where dupefind keeps its log, undo history and recovery folder."""
    return log_path().parent


def recovery_dir() -> Path:
    return data_dir() / "recovery"


def protected_dirs() -> list:
    """Folders that scans skip: the Trash locations and dupefind's own data."""
    dirs = [data_dir()]
    try:
        home = Path.home()
        dirs.append(home / ".Trash")
        dirs.append(Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "Trash")
    except RuntimeError:
        pass
    return dirs


def backend_name() -> str:
    forced = os.environ.get("DUPEFIND_TRASH_BACKEND")
    if forced in ("freedesktop", "macos", "windows", "recovery"):
        return forced
    if sys.platform == "darwin":
        return "macos"
    if os.name == "nt":
        return "windows"
    return "freedesktop"


def destination_label() -> str:
    """What to call the Trash on this system."""
    return "Recycle Bin" if backend_name() == "windows" else "Trash"


def _unique_name(directory: Path, name: str, extra_check=None) -> str:
    stem, suffix = os.path.splitext(name)
    candidate, n = name, 0
    while os.path.lexists(directory / candidate) or (extra_check and extra_check(candidate)):
        n += 1
        candidate = f"{stem}.{n}{suffix}"
    return candidate


# --------------------------------------------------------------------------- #
# Recovery folder (the safety net, works everywhere)
# --------------------------------------------------------------------------- #

def _trash_recovery(paths: Sequence[Path]) -> Iterator[Outcome]:
    for path in paths:
        path = Path(os.path.abspath(path))
        dest = None
        try:
            folder = recovery_dir() / time.strftime("%Y%m%d-%H%M%S")
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / _unique_name(folder, path.name)
            shutil.move(str(path), str(dest))
            if not dest.exists():
                raise OSError("the file did not arrive in the recovery folder")
            yield Outcome(True, "recovery", str(dest))
        except FileNotFoundError:
            yield Outcome(True, "gone")
        except OSError as exc:
            if dest is not None and dest.exists() and path.exists():
                try:
                    dest.unlink()  # a half-finished copy; the original is still in place
                except OSError:
                    pass
            yield Outcome(False, message=str(exc))


# --------------------------------------------------------------------------- #
# Linux / Unix: freedesktop.org Trash specification
# --------------------------------------------------------------------------- #

def _mount_point(path: Path) -> Path:
    p = Path(os.path.realpath(path.parent))
    while not os.path.ismount(p) and p != p.parent:
        p = p.parent
    return p


def _freedesktop_root(path: Path) -> tuple:
    """Return (trash folder to use, top directory of the volume or None)."""
    home_trash = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "Trash"
    anchor = home_trash
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    if os.stat(anchor).st_dev == os.lstat(path).st_dev:
        return home_trash, None
    top = _mount_point(path)
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return top / f".Trash-{uid}", top


def _trash_freedesktop_one(path: Path) -> Outcome:
    path = Path(os.path.abspath(path))
    root, top = _freedesktop_root(path)
    files, info = root / "files", root / "info"
    for folder in (files, info):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    stem, suffix = os.path.splitext(path.name)
    n = 0
    while True:
        name = path.name if n == 0 else f"{stem}.{n}{suffix}"
        info_file, dest = info / (name + ".trashinfo"), files / name
        if not os.path.lexists(dest):
            try:  # claim the name atomically
                fd = os.open(info_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                pass
        n += 1

    recorded = path if top is None else path.relative_to(top)
    text = (
        "[Trash Info]\n"
        f"Path={quote(os.fsencode(str(recorded)), safe='/')}\n"
        f"DeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.rename(path, dest)
    except FileNotFoundError:
        _silent_unlink(info_file)
        return Outcome(True, "gone")
    except OSError:
        _silent_unlink(info_file)
        raise
    return Outcome(True, "freedesktop", str(dest))


def _silent_unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _trash_freedesktop(paths: Sequence[Path]) -> Iterator[Outcome]:
    for path in paths:
        try:
            yield _trash_freedesktop_one(path)
        except OSError as exc:
            yield Outcome(False, message=str(exc))


# --------------------------------------------------------------------------- #
# macOS: NSFileManager.trashItemAtURL, called through osascript (no extra installs)
# --------------------------------------------------------------------------- #

_JXA = r'''
ObjC.import("Foundation");
function run(argv) {
  var fm = $.NSFileManager.defaultManager;
  var lines = [];
  for (var i = 0; i < argv.length; i++) {
    var res = Ref();
    var err = Ref();
    var url = $.NSURL.fileURLWithPath(argv[i]);
    var ok = fm.trashItemAtURLResultingItemURLError(url, res, err);
    if (ok) {
      var where = "";
      try { where = ObjC.unwrap(res[0].path); } catch (e) {}
      lines.push("OK\t" + where);
    } else {
      var why = "unknown error";
      try { why = ObjC.unwrap(err[0].localizedDescription); } catch (e) {}
      lines.push("ERR\t" + why);
    }
  }
  return lines.join("\n");
}
'''


def _run_jxa(chunk: list):
    """Trash a few files with one osascript call. Returns [(ok, text)] or None."""
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", _JXA] + chunk,
            capture_output=True, text=True, timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")  # osascript may print the result on either stream
    results = []
    for line in text.splitlines():
        if line.startswith("OK\t"):
            results.append((True, line[3:]))
        elif line.startswith("ERR\t"):
            results.append((False, line[4:]))
    return results if len(results) == len(chunk) else None


def _macos_manual(path: Path) -> Outcome:
    """Second choice on a Mac: move the file into ~/.Trash ourselves."""
    try:
        folder = Path.home() / ".Trash"
        if not folder.is_dir() or os.stat(folder).st_dev != os.lstat(path).st_dev:
            return Outcome(False, message="~/.Trash is not usable for this file")
        dest = folder / _unique_name(folder, path.name)
        os.rename(path, dest)
        return Outcome(True, "macos-trash", str(dest))
    except FileNotFoundError:
        return Outcome(True, "gone")
    except (OSError, RuntimeError) as exc:
        return Outcome(False, message=str(exc))


def _file_id(path: str):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _find_in_macos_trash(original: str, file_id: tuple) -> str:
    """Locate a file that was just moved to the Trash. Returns "" if it can't be found."""
    try:
        folders = [Path.home() / ".Trash"]
    except RuntimeError:
        folders = []
    if hasattr(os, "getuid"):  # other drives have their own Trash
        folders.append(_mount_point(Path(original)) / ".Trashes" / str(os.getuid()))
    for folder in folders:
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.inode() == file_id[1] and _file_id(entry.path) == file_id:
                        return entry.path
        except OSError:  # no such folder, or macOS doesn't let us look inside
            continue
    return ""


def _trash_macos(paths: Sequence[Path]) -> Iterator[Outcome]:
    absolute = [os.path.abspath(p) for p in paths]
    for start in range(0, len(absolute), 40):
        chunk = absolute[start:start + 40]
        before = [_file_id(p) for p in chunk]
        results = _run_jxa(chunk)
        for i, original in enumerate(chunk):
            if before[i] is None:
                yield Outcome(True, "gone")
                continue
            if not os.path.lexists(original):
                # It was moved, even if the reply was lost or claims otherwise.
                # Without a location, --undo explains how to use Put Back.
                where = results[i][1] if results is not None and results[i][0] else ""
                yield Outcome(True, "macos-trash", where or _find_in_macos_trash(original, before[i]))
                continue
            if results is None:
                yield _macos_manual(Path(original))
                continue
            ok, text = results[i]
            if ok:
                yield Outcome(False, message="the Trash reported success but the file is still there")
            else:
                manual = _macos_manual(Path(original))
                yield manual if manual.ok else Outcome(False, message=text)


# --------------------------------------------------------------------------- #
# Windows: Recycle Bin, via PowerShell (no extra installs)
# --------------------------------------------------------------------------- #

_PS_RECYCLE = r'''
param([string]$ListFile)
Add-Type -AssemblyName Microsoft.VisualBasic
$i = 0
foreach ($p in (Get-Content -LiteralPath $ListFile -Encoding UTF8)) {
  try {
    [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p, [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs, [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin)
    "OK`t$i"
  } catch {
    "ERR`t$i`t" + ($_.Exception.Message -replace "[\r\n]+", " ")
  }
  $i++
}
'''


def _run_powershell(chunk: list):
    """Recycle a few files. Returns {index: (ok, text)} or None."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            listing = Path(tmp) / "paths.txt"
            script = Path(tmp) / "recycle.ps1"
            listing.write_text("\n".join(chunk), encoding="utf-8")
            script.write_text(_PS_RECYCLE, encoding="utf-8-sig")
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), str(listing)],
                capture_output=True, text=True, timeout=600,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    results = {}
    for line in (proc.stdout or "").splitlines():
        parts = line.split("\t", 2)
        if len(parts) >= 2 and parts[0] in ("OK", "ERR") and parts[1].isdigit():
            results[int(parts[1])] = (parts[0] == "OK", parts[2] if len(parts) > 2 else "")
    return results


def _trash_windows(paths: Sequence[Path]) -> Iterator[Outcome]:
    absolute = [os.path.abspath(p) for p in paths]
    for start in range(0, len(absolute), 100):
        chunk = absolute[start:start + 100]
        if any("\n" in p or "\r" in p for p in chunk):
            for _ in chunk:
                yield Outcome(False, message="the file name contains a line break")
            continue
        results = _run_powershell(chunk)
        for i, original in enumerate(chunk):
            if results is None or i not in results:
                yield Outcome(False, message="the Recycle Bin did not answer")
                continue
            ok, text = results[i]
            if ok and not os.path.lexists(original):
                yield Outcome(True, "windows-bin", "")
            elif ok:
                yield Outcome(False, message="the Recycle Bin reported success but the file is still there")
            else:
                yield Outcome(False, message=text or "could not be sent to the Recycle Bin")


# --------------------------------------------------------------------------- #
# The remover used by --delete
# --------------------------------------------------------------------------- #

class TrashRemover:
    """Moves files to the Trash, falling back to the recovery folder."""

    def remove(self, paths: Sequence[Path]) -> Iterator[Outcome]:
        name = backend_name()
        stream = {
            "macos": _trash_macos,
            "windows": _trash_windows,
            "freedesktop": _trash_freedesktop,
            "recovery": _trash_recovery,
        }[name](paths)
        for path, outcome in zip(paths, stream):
            if outcome.ok or name == "recovery":
                yield outcome
                continue
            fallback = next(_trash_recovery([path]))
            if fallback.ok:
                yield fallback
            else:
                yield Outcome(False, message=f"{outcome.message} (and the recovery folder failed: {fallback.message})")


# --------------------------------------------------------------------------- #
# Undo
# --------------------------------------------------------------------------- #

def restore_item(item: dict) -> tuple:
    """Put one file back where it came from. Returns (status, message).

    status is one of:
      "restored"  the file is back
      "gone"      it is no longer in the Trash, so there is nothing to restore
      "manual"    dupefind can't do this one; the user must use the Trash / Recycle Bin
      "blocked"   something is in the way (will be retried by the next --undo)
    """
    kind = item.get("kind", "")
    original = Path(item["original"])
    location = item.get("location", "")

    if kind == "windows-bin" or not location:
        return "manual", "open the Recycle Bin (or Trash), select the file and choose Restore / Put Back"
    source = Path(location)
    if not os.path.lexists(source):
        return "gone", "it is no longer in the Trash (it may have been emptied)"
    if os.path.lexists(original):
        return "blocked", "a file already exists at the original location"
    try:
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(original))
    except PermissionError:
        if kind == "macos-trash":
            return "blocked", "macOS blocked access to the Trash. In Finder, open the Trash, select it and choose File > Put Back"
        return "blocked", "permission denied"
    except OSError as exc:
        return "blocked", str(exc)
    if kind == "freedesktop":
        _silent_unlink(source.parent.parent / "info" / (source.name + ".trashinfo"))
    return "restored", ""

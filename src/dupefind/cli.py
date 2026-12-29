"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from collections import Counter

from . import __version__
from .core import PermanentRemover, ScanStats, delete_duplicates, find_duplicates, plan_deletions
from .folders import find_duplicate_folders
from .journal import Journal
from .log import RunLog, log_path, read_tail
from .trash import KIND_LABELS, TrashRemover, destination_label, protected_dirs, recovery_dir, restore_item

_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}
_DEFAULT_LOG_LINES = 50

_EPILOG = """\
examples:
  dupefind                          scan the current folder
  dupefind ~/Documents              scan a specific folder
  dupefind ~/Photos ~/Backups       scan several folders together (finds copies across them)
  dupefind ~/Documents -m 1M        ignore files smaller than 1 MB
  dupefind -x .git -x '*.tmp'       skip matching files and folders
  dupefind --folders                find whole folders that are copies, at any depth
  dupefind --delete                 review, then move extra copies to the Trash (asks first)
  dupefind --delete --keep newest   keep the newest copy in each group
  dupefind --delete --permanent     delete for good instead (no Trash, no undo)
  dupefind --undo                   put back the files from the last deletion
  dupefind --json > dupes.json      save results as JSON
  dupefind --logs                   show recent activity (scans, deletions, undos)
  dupefind --logs --lines 0         show the whole log
  dupefind help                     show this message

Every scan ends with a summary: folders scanned, files checked, duplicate
groups, space you could reclaim, and how many groups span more than one folder.

--folders compares whole folders instead of single files. Two folders match when
all names and contents inside them match, even if one is at the top and the
other is buried deep down, or nested inside the first. It only reports them.

Without --delete, dupefind only reads files and never changes anything.
--delete moves files to the Trash (the Recycle Bin on Windows) instead of
deleting them, so nothing is lost straight away. The space is freed when you
empty the Trash. Run --undo to put files back; repeat it to go further back.
Use --permanent to skip the Trash: those files cannot be restored.

Every scan, deletion and undo is recorded in a log; view it with --logs.
"""


def parse_size(text: str) -> int:
    """Parse sizes like '500', '10k', '5M', '1.5G' into bytes."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmgt]?)b?", text.strip(), re.I)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid size: {text!r}")
    number, unit = match.groups()
    return int(float(number) * _UNITS[unit.lower()])


def format_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def _n(count: int, word: str) -> str:
    """'1 file', '2 files' (with thousands separators)."""
    return f"{count:,} {word}" + ("" if count == 1 else "s")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dupefind",
        description="Find duplicate files by content, and optionally move the extra copies to the Trash.",
        epilog=_EPILOG + f"\nLog file: {log_path()}\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths", nargs="*", default=None,
        help="folders to scan, as many as you like (default: current folder)",
    )
    parser.add_argument(
        "-m", "--min-size", type=parse_size, default=1,
        help="ignore files smaller than this, e.g. 10k, 5M (default: 1 byte)",
    )
    parser.add_argument(
        "-x", "--exclude", action="append", default=[], metavar="PATTERN",
        help="skip files/folders matching this glob (repeatable), e.g. -x .git -x '*.tmp'",
    )
    parser.add_argument(
        "-f", "--folders", action="store_true",
        help="find duplicate folders instead of files, however deeply nested (report only); "
             "--min-size then applies to a folder's total size",
    )
    parser.add_argument(
        "-d", "--delete", action="store_true",
        help="move extra copies to the Trash, keeping one file per group (shows a plan and asks first)",
    )
    parser.add_argument(
        "-k", "--keep", choices=["first", "oldest", "newest"], default=None,
        help="with --delete, which copy to keep: first found (default), oldest, or newest",
    )
    parser.add_argument("-y", "--yes", action="store_true", help="with --delete, skip the confirmation prompt")
    parser.add_argument(
        "--permanent", action="store_true",
        help="with --delete, delete for good instead of using the Trash (cannot be undone)",
    )
    parser.add_argument("--undo", action="store_true", help="put back the files from the most recent deletion and exit")
    parser.add_argument("--json", action="store_true", help="output JSON instead of text")
    parser.add_argument("--check", action="store_true", help="exit with status 1 if duplicates are found")
    parser.add_argument("--logs", action="store_true", help="show the activity log and exit")
    parser.add_argument(
        "-n", "--lines", type=int, default=None, metavar="N",
        help=f"with --logs, how many recent lines to show (default: {_DEFAULT_LOG_LINES}; 0 shows everything)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _confirm(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() == "yes"
    except EOFError:
        return False


def _print_rows(title: str, rows: list) -> None:
    print(title)
    width = max((len(label) for label, _ in rows if label), default=0)
    for label, value in rows:
        print(f"  {label:<{width}}  {value}" if label else f"  {'':<{width}}  {value}")


def _scan_summary_rows(groups: list, stats: ScanStats, wasted: int, folders: bool = False) -> list:
    extra = sum(len(g.paths) - 1 for g in groups)
    rows = []
    if len(stats.roots) == 1:
        rows.append(("Folder scanned", stats.roots[0]["path"]))
    else:
        rows.append(("Folders scanned", f"{len(stats.roots)}"))
        for root in stats.roots:
            rows.append((
                "",
                f"{root['path']}: {_n(root['files'], 'file')} ({format_size(root['bytes'])}), "
                f"{root['duplicates']:,} in duplicate groups",
            ))
    rows.append(("Files checked", f"{stats.files:,} ({format_size(stats.bytes)})"))
    copies = "extra copy" if extra == 1 else "extra copies"
    rows.append(("Duplicate folders" if folders else "Duplicate groups", (f"{_n(len(groups), 'group')} ({extra:,} {copies})" if folders
                                                 else f"{len(groups):,} ({extra:,} {copies})")))
    rows.append(("Space reclaimable", format_size(wasted)))
    if len(stats.roots) > 1:
        n = stats.cross_folder_groups
        rows.append(("Across folders", f"{n:,} of those {'group has' if n == 1 else 'groups have'} copies in more than one folder"))
    rows.append(("Time", f"{stats.seconds:.1f} s"))
    return rows


def _print_folder_groups(groups: list) -> None:
    for i, group in enumerate(groups, 1):
        print(
            f"Group {i}: {len(group.paths)} identical folders, {_n(group.files, 'file')}, "
            f"{format_size(group.size)} each ({format_size(group.wasted)} wasted)"
        )
        for path in group.paths:
            note = "  (has a copy of itself nested inside)" if path in group.outer else ""
            print(f"  {path}{os.sep if path.name else ''}{note}")
        print()


def _show_logs(count: int) -> int:
    path = log_path()
    if not path.exists():
        print("No log yet. dupefind records every scan, deletion and undo in:")
        print(f"  {path}")
        return 0
    try:
        lines, total = read_tail(path, count)
    except OSError as exc:
        print(f"Could not read the log ({path}): {exc}", file=sys.stderr)
        return 1
    print(f"Log file: {path}")
    print()
    if not lines:
        print("(the log is empty)")
    for line in lines:
        print(line)
    if len(lines) < total:
        print()
        print(f"Showing the last {len(lines)} of {total} lines. Use --lines 0 to show everything.")
    return 0


def _run_delete(groups: list, keep: str, assume_yes: bool, permanent: bool,
                log: RunLog, journal: Journal, command: str) -> int:
    if not groups:
        print("No duplicates found.")
        return 0

    plan = plan_deletions(groups, keep)
    total_files = sum(len(item.extras) for item in plan)
    total_bytes = sum(item.freed for item in plan)
    place = destination_label()
    verb = "DELETE" if permanent else "TRASH"

    for i, item in enumerate(plan, 1):
        print(f"Group {i}:")
        print(f"  {'KEEP':<8}{item.keeper}")
        for path in item.extras:
            print(f"  {verb:<8}{path}")
        print()
    if permanent:
        print(f"{_n(total_files, 'file')} will be PERMANENTLY deleted, freeing {format_size(total_bytes)}. This cannot be undone.")
        prompt = "Type 'yes' to delete them permanently: "
    else:
        print(f"{_n(total_files, 'file')} will be moved to the {place} ({format_size(total_bytes)}). Undo any time with: dupefind --undo")
        prompt = f"Type 'yes' to move them to the {place}: "
    log.write("PLAN", f"keep={keep} | mode={'permanent' if permanent else 'trash'} | {len(plan)} group(s) | "
                      f"{_n(total_files, 'file')}, about {format_size(total_bytes)}")

    if not assume_yes and not _confirm(prompt):
        print("Cancelled. Nothing was changed.")
        log.write("CANCEL", "not confirmed, nothing was changed")
        return 1

    batch = None if permanent else journal.start_batch(command)
    where = Counter()   # label -> number of files
    moved_bytes = [0]
    recovery_used = [False]

    def record(path, keeper, size, digest, outcome):
        moved_bytes[0] += size
        label = KIND_LABELS.get(outcome.kind, outcome.kind)
        where[label] += 1
        detail = f"{path} | identical to kept {keeper} | {format_size(size)} | sha256:{digest[:12]}"
        if outcome.kind == "permanent":
            log.write("DELETE", detail)
            return
        if outcome.location:
            detail += f" | -> {outcome.location}"
        if outcome.kind == "recovery":
            recovery_used[0] = True
            log.write("MOVE", detail)
        else:
            log.write("TRASH", detail)
        journal.record(batch, str(path), outcome.kind, outcome.location, size)

    remover = PermanentRemover() if permanent else TrashRemover()
    removed, freed, errors = delete_duplicates(plan, on_delete=record, remover=remover)

    print()
    if permanent:
        print(f"Permanently deleted {_n(removed, 'file')}, freed {format_size(freed)}.")
    elif removed == 0:
        print("No files were moved.")
    elif len(where) == 1:
        print(f"Moved {_n(removed, 'file')} to the {next(iter(where))}.")
    else:
        parts = ", ".join(f"{count} to the {label}" for label, count in where.items())
        print(f"Moved {_n(removed, 'file')}: {parts}.")
    for path, message in errors:
        print(f"  could not remove {path}: {message}", file=sys.stderr)
        log.write("ERROR", f"{path}: {message}")
    if journal.failed:
        print("Warning: could not save the undo history, so --undo will not work for this deletion.", file=sys.stderr)
    log.write("DONE", f"removed={removed} | freed={format_size(freed)} | errors={len(errors)} | mode={'permanent' if permanent else 'trash'}")

    rows = []
    if permanent:
        rows.append(("Deleted permanently", f"{_n(removed, 'file')} ({format_size(moved_bytes[0])})"))
        rows.append(("Space freed", format_size(freed)))
        rows.append(("Undo", "not possible for permanent deletions"))
    else:
        if len(where) == 1:
            rows.append((f"Moved to {next(iter(where))}", _n(removed, "file")))
        elif where:
            rows.append(("Moved", ", ".join(f"{c} to {l}" for l, c in where.items())))
        else:
            rows.append(("Moved", "nothing"))
        rows.append(("Size", format_size(moved_bytes[0])))
        rows.append(("Space", f"{format_size(freed)} will be freed when you empty the {place}"))
        if recovery_used[0]:
            rows.append(("Recovery folder", str(recovery_dir())))
        if removed:
            rows.append(("Undo", "dupefind --undo"))
    if errors:
        rows.append(("Not removed", f"{len(errors)} (see the messages above)"))
    print()
    _print_rows("Summary", rows)
    return 1 if errors else 0


def _run_undo(log: RunLog) -> int:
    journal = Journal()
    found = journal.latest_pending()
    if not found:
        print("Nothing to undo. (Files deleted with --permanent can't be restored.)")
        return 0
    batch, items = found
    print(f"Undoing the deletion from {batch['time']}: {_n(len(items), 'file')}")
    log.write("UNDO", f"restoring {_n(len(items), 'file')} from the deletion at {batch['time']}")

    counts = Counter()
    for item in items:
        status, message = restore_item(item)
        counts[status] += 1
        original = item["original"]
        if status == "restored":
            print(f"  restored      {original}")
            log.write("UNDO", f"restored {original}")
            journal.restored(batch["id"], original, "restored")
        else:
            print(f"  not restored  {original}: {message}")
            log.write("UNDO", f"not restored {original}: {message}")
            if status in ("gone", "manual"):  # nothing more dupefind can do, so don't retry forever
                journal.restored(batch["id"], original, status)

    print()
    rows = [("Restored", f"{counts['restored']} of {len(items)}")]
    if counts["gone"]:
        rows.append(("No longer in the Trash", str(counts["gone"])))
    if counts["manual"]:
        rows.append(("Restore by hand", f"{counts['manual']} (use the Trash / Recycle Bin, see above)"))
    if counts["blocked"]:
        rows.append(("Blocked", f"{counts['blocked']} (fix the problem above, then run dupefind --undo again)"))
    elif journal.pending_batches():
        rows.append(("More to undo", "earlier deletions are still restorable: run dupefind --undo again"))
    _print_rows("Summary", rows)
    if journal.failed:
        print("Warning: could not update the undo history.", file=sys.stderr)
    return 0 if counts["restored"] == len(items) else 1


def _make_output_safe() -> None:
    """Never crash while printing an odd file name.

    File names can contain bytes that aren't valid UTF-8, or characters the
    console can't display. Show those as escapes instead of raising.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass


def _main(argv: list) -> int:
    if argv == ["help"] and not os.path.isdir("help"):
        argv = ["--help"]

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.lines is not None and args.lines < 0:
        parser.error("--lines must be 0 or more")
    if args.logs or args.undo:
        mode = "--logs" if args.logs else "--undo"
        clashes = [
            name for name, used in (
                ("--logs", args.logs and args.undo), ("folders to scan", bool(args.paths)), ("--delete", args.delete),
                ("--folders", args.folders), ("--json", args.json), ("--check", args.check), ("--keep", bool(args.keep)),
                ("--yes", args.yes), ("--permanent", args.permanent),
            ) if used
        ]
        if clashes:
            parser.error(f"{mode} can't be combined with " + ", ".join(clashes))
        if args.logs:
            return _show_logs(_DEFAULT_LOG_LINES if args.lines is None else args.lines)
        if args.lines is not None:
            parser.error("--lines only works together with --logs")
        log = RunLog()
        log.write("RUN", f"dupefind {__version__} {shlex.join(argv)}".rstrip())
        try:
            return _run_undo(log)
        finally:
            log.close()
    if args.lines is not None:
        parser.error("--lines only works together with --logs")
    if args.folders and args.delete:
        parser.error("--folders only reports duplicate folders, it can't be combined with --delete")
    if args.delete and (args.json or args.check):
        parser.error("--delete cannot be combined with --json or --check")
    if not args.delete and (args.keep or args.yes or args.permanent):
        parser.error("--keep, --yes and --permanent only work together with --delete")

    paths = args.paths or ["."]
    for path in paths:
        if not os.path.isdir(path):
            parser.error(f"not a directory: {path}")

    log = RunLog()
    log.write("RUN", f"dupefind {__version__} {shlex.join(argv)}".rstrip())
    try:
        stats = ScanStats()
        find = find_duplicate_folders if args.folders else find_duplicates
        groups = find(
            paths, exclude=args.exclude, min_size=args.min_size, stats=stats, skip_dirs=protected_dirs(),
        )
        wasted = sum(g.wasted for g in groups)
        log.write("SCAN", f"{', '.join(paths)} | {_n(stats.files, 'file')} checked | "
                          f"{len(groups)} duplicate {'folder ' if args.folders else ''}group(s), {format_size(wasted)} reclaimable")

        if args.delete:
            return _run_delete(
                groups, args.keep or "first", args.yes, args.permanent, log, Journal(), shlex.join(argv),
            )

        rows = _scan_summary_rows(groups, stats, wasted, args.folders)
        if args.json:
            payload = {
                "groups": [
                    {"size": g.size, "wasted": g.wasted, "paths": [str(p) for p in g.paths],
                     **({"files": g.files, "contains_nested_copy": [str(p) for p in g.outer]} if args.folders else {})}
                    for g in groups
                ],
                "total_wasted": wasted,
                "summary": {
                    "folders": [dict(r) for r in stats.roots],
                    "files_checked": stats.files,
                    "bytes_checked": stats.bytes,
                    "duplicate_groups": len(groups),
                    "extra_copies": sum(len(g.paths) - 1 for g in groups),
                    "reclaimable_bytes": wasted,
                    "cross_folder_groups": stats.cross_folder_groups,
                    "seconds": round(stats.seconds, 3),
                },
            }
            json.dump(payload, sys.stdout, indent=2)
            print()
        else:
            if not groups:
                print("No duplicate folders found." if args.folders else "No duplicates found.")
            elif args.folders:
                _print_folder_groups(groups)
            else:
                for i, group in enumerate(groups, 1):
                    print(
                        f"Group {i}: {len(group.paths)} files, {format_size(group.size)} each "
                        f"({format_size(group.wasted)} wasted)"
                    )
                    for path in group.paths:
                        print(f"  {path}")
                    print()
            _print_rows("Summary", rows)
            if groups and not args.folders:
                print()
                print("Run 'dupefind --delete' to move the extra copies to the Trash.")

        return 1 if (args.check and groups) else 0
    except KeyboardInterrupt:
        log.write("INTERRUPT", "stopped by user (Ctrl-C)")
        raise
    finally:
        log.close()


def main(argv: list | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    _make_output_safe()
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        # Output was cut off, e.g. `dupefind | head`. Point stdout at nowhere so
        # Python doesn't complain again while shutting down.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        return 0

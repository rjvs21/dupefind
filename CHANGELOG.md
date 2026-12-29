# Changelog

## 1.3.1 - 2026-12-29

- Fixed `--delete` on macOS: the Trash helper crashed after the first file of a batch, so that file was moved to the Trash but reported as "No files were moved" and `--undo` could not restore it. Moved files are now always recorded.

## 1.3.0 - 2026-12-29

- New `--folders` option finds whole folders that are copies of each other, at any depth, including a folder with a copy of itself nested inside. It only reports them; it can't be combined with `--delete`.

## 1.2.0 - 2026-12-09

- `--delete` now moves files to the Trash (Recycle Bin on Windows) instead of deleting them. Use `--permanent` for the old behaviour.
- New `dupefind --undo` restores the most recent deletion, exactly where the files were. Repeat it to go back further. It never overwrites anything.
- If the Trash can't be used for a file, it goes to dupefind's own recovery folder instead. A file is never permanently deleted as a fallback.
- Every scan and deletion now ends with a summary (folders, files checked, duplicate groups, reclaimable space, groups that span several folders, time). `--json` includes it.
- Scanning several folders at once now has a per-folder breakdown and a count of groups with copies in more than one folder.
- Trash folders inside a scanned folder (and dupefind's own recovery folder) are skipped, so trashed files aren't found again.
- The log records `TRASH`, `MOVE` and `UNDO` events with where each file went.
- Updated help.

## 1.1.0 - 2026-12-08

- New activity log. Every run, scan result, delete plan, individual deletion (with the kept copy and a SHA-256 fingerprint), failure, cancellation and interruption is recorded.
- New `dupefind --logs` command to view it (`--lines N` to choose how many lines, `0` for all).
- Hard-linked duplicates are now removed completely, and "freed" reports space actually released.
- Deleting re-verifies every file byte for byte right before removal.
- Clean handling of Ctrl-C, closed pipes, and file names that can't be displayed.
- `--keep` / `--yes` / `--lines` now give an error when used without the option they depend on.

## 1.0.0 - 2026-12-08

First public release.

- Find duplicate files by content (size, then partial hash, then full SHA-256).
- `--delete` removes extra copies after showing a plan and asking for confirmation;
  `--keep first|oldest|newest` chooses which copy stays; `--yes` skips the prompt.
- `--min-size`, `--exclude`, `--json` and `--check` options.
- `dupefind help` and `--help` with examples.
- One-step installers for macOS/Linux (`install.sh`) and Windows (`install.ps1` / `install.bat`)
  that set up the `dupefind` command and PATH automatically.
- CI on Linux, macOS and Windows, including the installers.

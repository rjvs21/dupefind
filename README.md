# dupefind

[![CI](https://github.com/rjvs21/dupefind/actions/workflows/ci.yml/badge.svg)](https://github.com/rjvs21/dupefind/actions/workflows/ci.yml)

Find duplicate files on your computer, see how much space they waste, and
(optionally) move the extra copies to the Trash. It can also find whole folders
that are copies of each other. You can scan as many folders as you like at
once, and undo a deletion with one command. Works on macOS, Windows and Linux.
No dependencies beyond Python.

```
$ dupefind ~/Photos ~/Backups
Group 1: 3 files, 4.2 MB each (8.4 MB wasted)
  Photos/IMG_0042.jpg
  Photos/old/IMG_0042 (1).jpg
  Backups/IMG_0042.jpg

Summary
  Folders scanned    2
                     Photos: 1,204 files (3.4 GB), 14 in duplicate groups
                     Backups: 980 files (2.1 GB), 20 in duplicate groups
  Files checked      2,184 (5.5 GB)
  Duplicate groups   12 (22 extra copies)
  Space reclaimable  412.0 MB
  Across folders     5 of those groups have copies in more than one folder
  Time               1.8 s

Run 'dupefind --delete' to move the extra copies to the Trash.
```

By default `dupefind` **only reads files**. Nothing is touched unless you run
it with `--delete` and confirm, and even then files are moved to the
**Trash**, not permanently deleted.

---

## Install

You need **Python 3.9 or newer**. Check with `python3 --version` (Mac/Linux) or
`py --version` (Windows). If you don't have it, see [Getting Python](#getting-python).

The installer does everything for you: it puts `dupefind` on your computer,
creates the `dupefind` command, and adds it to your PATH. No admin rights or
`sudo` needed, and no extra commands to run.

### macOS and Linux

Open **Terminal** and paste:

```bash
curl -fsSL https://raw.githubusercontent.com/rjvs21/dupefind/HEAD/install.sh | sh
```

Prefer to look at the script first, or already have the files?

```bash
git clone https://github.com/rjvs21/dupefind.git
cd dupefind
sh install.sh
```

(Downloaded a ZIP instead? Unzip it, open Terminal in that folder and run `sh install.sh`.)

When it finishes, **close Terminal and open a new window**, then run `dupefind help`.
The new window is needed once so your PATH change takes effect.

### Windows

Open **PowerShell** and paste:

```powershell
irm https://raw.githubusercontent.com/rjvs21/dupefind/HEAD/install.ps1 | iex
```

Or download the ZIP from GitHub, unzip it, and **double-click `install.bat`**.

When it finishes, **close the window and open a new PowerShell or Command
Prompt**, then run `dupefind help`.

### What the installer does

- Copies dupefind to `~/.dupefind` (Mac/Linux) or `%LOCALAPPDATA%\dupefind` (Windows).
- Creates a `dupefind` command in `~/.local/bin` (Mac/Linux) or `%LOCALAPPDATA%\dupefind\bin` (Windows).
- Adds that folder to your PATH if it isn't there already (your shell config file on Mac/Linux, your user PATH on Windows).
- Remembers which Python it found, so it keeps working even if you later change Python versions.
- Is safe to run again. Re-running it **updates** dupefind.

### Update

Run the same install command again.

### Uninstall

```bash
sh install.sh --uninstall                                    # Mac/Linux, from the dupefind folder
```
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall   # Windows, from the dupefind folder
```

### Other ways to install

If you already use Python tooling:

```bash
pipx install git+https://github.com/rjvs21/dupefind.git
```

---

## Use it

Go to the folder you want to check and run:

```bash
dupefind
```

Or point it at any folder:

```bash
dupefind ~/Documents                  # Mac/Linux
dupefind $HOME\Documents              # Windows PowerShell
```

### Scan several folders at once

List as many folders as you want. They are scanned together, so a file in one
folder is matched against copies in all the others:

```bash
dupefind ~/Photos ~/Backups ~/Downloads
dupefind /Volumes/External/Photos ~/Pictures   # works across drives too
```

The summary shows what was found in each folder and how many groups have
copies in more than one folder. Folders that overlap (for example `.` and
`./sub`) are fine: each file is counted once.

Handy options:

```bash
dupefind -m 1M                  # ignore files smaller than 1 MB
dupefind -x .git -x node_modules  # skip folders by name
dupefind -x "*.tmp"             # skip files by pattern (quote the *)
dupefind --folders              # find duplicate folders instead of files (see below)
dupefind --json > dupes.json    # machine-readable output (includes the summary)
dupefind --check                # exit code 1 if duplicates exist (for scripts and CI)
dupefind --logs                 # show recent activity: every scan, deletion and undo
dupefind help                   # show every option with examples
```

### Find duplicate folders

```bash
dupefind --folders ~/Documents
```

Reports whole folders that are copies of each other, even when one sits at the
top and the other is buried deep down:

```
Group 1: 2 identical folders, 214 files, 1.1 GB each (1.1 GB wasted)
  Documents/Photos/
  Documents/old/backup/Photos/

Group 2: 2 identical folders, 12 files, 3.0 MB each (3.0 MB wasted)
  Documents/Taxes/  (has a copy of itself nested inside)
  Documents/Taxes/Taxes/
```

- Folders match when **everything** inside matches: the same names, subfolders and file contents. The folders' own names can differ.
- The shallowest copy is listed first. Subfolders of a reported copy aren't listed again.
- One extra or unreadable file makes folders different. If system files get in the way, skip them: `-x .DS_Store -x Thumbs.db`.
- `-m` applies to a folder's total size here, so small files are still compared.
- It works with several folders, `--json` and `--check`. It only reports: it can't be combined with `--delete`. **Before removing a folder marked "has a copy of itself nested inside", remember that the other copy is in it.**

### The summary

Every scan ends with a summary: the folders scanned (with a line for each when
there are several), how many files were checked, the duplicate groups and
extra copies, the space you could reclaim, how many groups span more than one
folder, and how long it took. Every deletion ends with a summary of what was
moved, where it went, how much space it will free, and how to undo it.

### Moving duplicates to the Trash

```bash
dupefind --delete
```

You'll see a plan first. One file in each group is marked `KEEP`, the others
`TRASH`, and nothing happens until you type `yes`:

```
Group 1:
  KEEP    Photos/IMG_0042.jpg
  TRASH   Photos/old/IMG_0042 (1).jpg
  TRASH   Backups/IMG_0042.jpg

2 files will be moved to the Trash (8.4 MB). Undo any time with: dupefind --undo
Type 'yes' to move them to the Trash:
```

```bash
dupefind --delete --keep newest   # keep the newest copy in each group
dupefind --delete --keep oldest   # keep the oldest copy
dupefind --delete --yes           # skip the prompt
```

- `--keep first` is the default. It keeps the file found first: the one in the shallowest folder, then alphabetical.
- Files go to the **Trash** (the **Recycle Bin** on Windows), so nothing is lost straight away. **Disk space is only freed when you empty the Trash.**
- The last copy is never removed. Right before removing a file, it is re-read and compared with the kept file byte for byte, so anything that changed since the scan is skipped and reported. (This means deleting takes about as long as scanning the duplicates again.)
- If a duplicate has hard links (several names for the same file), all of its names are moved, and the plan lists each one, so the space is really freed.
- `--delete` can't be combined with `--json` or `--check`, and `--keep` / `--yes` / `--permanent` only work together with `--delete`.

### Undo

```bash
dupefind --undo
```

Puts back every file from the most recent deletion, exactly where it was.
Run it again to go back one more deletion, and so on. dupefind never
overwrites anything: if a new file now sits at the old location, that file is
left alone and the one from the Trash stays safe in the Trash.

```
Undoing the deletion from 2026-12-09 14:05:41: 2 files
  restored      /Users/you/Photos/old/IMG_0042 (1).jpg
  restored      /Users/you/Backups/IMG_0042.jpg

Summary
  Restored  2 of 2
```

### Where do the files go?

| System | Destination | How `--undo` works |
| --- | --- | --- |
| **macOS** | The Finder Trash (using Apple's own file API) | Automatic. If macOS blocks access to the Trash, or a file can't be found there, dupefind tells you which files to restore with Finder's **File > Put Back** |
| **Windows** | The Recycle Bin | Restore from the Recycle Bin (right-click > Restore). `--undo` tells you which files |
| **Linux** | The standard freedesktop Trash, including a separate Trash on other drives | Automatic |

**Safety net:** if the Trash can't be used for a file (no permission, a full or
read-only drive, an unusual setup), that file is moved to dupefind's own
**recovery folder** next to the log instead, and the summary tells you so. `--undo` restores
from there too. **A file is never permanently deleted as a fallback.** If it
can't be moved anywhere, it stays exactly where it was and is reported as an error.

### Permanent deletion

If you do want files gone immediately (to free space right now, for example):

```bash
dupefind --delete --permanent
```

The plan then says **PERMANENTLY** and the files **cannot be restored**: no
Trash, no `--undo`. Use it deliberately.

### Activity log

dupefind keeps a log of everything it does, so you can always check what was
scanned and, more importantly, **exactly which files were moved or deleted**:

```bash
dupefind --logs              # the 50 most recent lines
dupefind --logs --lines 200  # more lines
dupefind --logs --lines 0    # the whole log
```

```
Log file: /Users/you/.local/state/dupefind/dupefind.log

2026-12-09 14:05:40  RUN       dupefind 1.3.1 /Users/you/Photos /Users/you/Backups --delete
2026-12-09 14:05:41  SCAN      /Users/you/Photos, /Users/you/Backups | 2,184 files checked | 12 duplicate group(s), 412.0 MB reclaimable
2026-12-09 14:05:41  PLAN      keep=first | mode=trash | 22 files, about 412.0 MB
2026-12-09 14:05:42  TRASH     /Users/you/Backups/IMG_0042.jpg | identical to kept /Users/you/Photos/IMG_0042.jpg | 4.2 MB | sha256:9f86d081884c | -> /Users/you/.Trash/IMG_0042.jpg
2026-12-09 14:05:43  DONE      removed=22 | freed=412.0 MB | errors=0 | mode=trash
```

- Each removal line names the file, the identical copy that was kept, its size, the start of its SHA-256 fingerprint, and where it went. Event names: `TRASH` (Trash / Recycle Bin), `MOVE` (recovery folder), `DELETE` (permanent), `UNDO`, `PLAN`, `CANCEL`, `ERROR`, `INTERRUPT`.
- The log is a plain text file, one event per line, so you can open it in any editor or search it with `grep`.
- **Location:** `~/.local/state/dupefind/dupefind.log` on Mac and Linux, `%LOCALAPPDATA%\dupefind-logs\dupefind.log` on Windows. `dupefind --logs` always prints the exact path. To use a different file, set the `DUPEFIND_LOG_FILE` environment variable. The undo history and the recovery folder live in the same folder.
- When the log passes 5 MB it is renamed to `dupefind.log.1` and a fresh one starts.
- The log, undo history and recovery folder survive uninstalling dupefind. Delete the folder yourself if you want them gone.
- If the log or undo history can't be written (for example a read-only disk), dupefind carries on and tells you `--undo` won't be available for that run.

### All options

| Option | Description |
| --- | --- |
| `paths` | Folders to scan, as many as you like (default: the current folder) |
| `-m`, `--min-size SIZE` | Ignore files smaller than `SIZE` (`10k`, `5M`, `1.5G`; default 1 byte). With `--folders`: a folder's total size |
| `-x`, `--exclude PATTERN` | Skip files/folders matching a glob. Repeatable |
| `-f`, `--folders` | Find duplicate folders instead of files, at any depth (report only) |
| `-d`, `--delete` | Move extra copies to the Trash, keeping one per group (asks first) |
| `-k`, `--keep RULE` | With `--delete`: `first` (default), `oldest` or `newest` |
| `-y`, `--yes` | With `--delete`: skip the confirmation prompt |
| `--permanent` | With `--delete`: delete for good instead of using the Trash (cannot be undone) |
| `--undo` | Put back the files from the most recent deletion (repeat to go further back) |
| `--logs` | Show the activity log and exit |
| `-n`, `--lines N` | With `--logs`: how many recent lines to show (default 50; `0` = all) |
| `--json` | Output JSON |
| `--check` | Exit with status 1 if any duplicates are found |
| `-h`, `--help` | Show help (also: `dupefind help`) |
| `--version` | Show version |

---

## Good to know

**It finds exact copies only.** Two files count as duplicates when their
contents are byte-for-byte identical. File names, folders and dates don't
matter, so `IMG_1234.jpg` and `vacation copy.jpg` match. This works for any
file type: photos, videos, documents, music.

It will **not** match files that look the same but differ internally, such as a
resized or edited photo, the same picture saved as HEIC and JPG, or an image
re-compressed by a messaging app. Even a changed metadata tag inside a photo
(location, capture time) makes it a different file.

**Photos app on Mac.** Don't delete files from inside a `Photos Library.photoslibrary`
package, because that can corrupt the library. Scan exported or regular folders
instead, and use Photos' own Duplicates album for the library.

**What it skips.** Symlinks are ignored. Hard links to the same file aren't
reported, since they don't use extra space. Empty files are ignored by default
(use `-m 0` to include them). Files it can't read are skipped quietly. Trash
folders found *inside* a scanned folder (`.Trash`, `.Trashes`, `$RECYCLE.BIN`,
`.Trash-1000`, the freedesktop Trash) and dupefind's own recovery folder are
skipped, so files you already moved to the Trash aren't reported again. (You
can still scan a Trash folder deliberately by naming it.)

**How it works.** To avoid reading every file in full, candidates are narrowed
in three steps: group by file size, then compare a hash of the first 64 KiB,
then compare a full SHA-256 hash. Only files that match at every step are
reported.

---

## Troubleshooting

**`dupefind: command not found` / "not recognized"**
Open a **new** terminal window. The installer changes your PATH, and only new
windows pick that up. Still stuck? Run the installer again and read its last
message.

**`dupefind` stopped working after I changed or uninstalled Python**
The installer remembers the Python it found. Run the installer again to point it at your current one.

**"Python 3.9 or newer was not found"**
See [Getting Python](#getting-python), then run the installer again.

**Windows says "running scripts is disabled"**
Use `install.bat` (double-click it), or paste the `irm ... | iex` command
instead of running `install.ps1` directly.

**Windows shows "Windows protected your PC"** (SmartScreen)
Click **More info**, then **Run anyway**. The script is plain text you can read first.

**Mac: "macOS blocked access to the Trash" when undoing**
macOS protects the Trash folder. Open the Trash in Finder, select the files named in the message and choose **File > Put Back**.

**Mac: `--delete` said "No files were moved", but a file is gone**
This was a bug in versions before 1.3.1. The file is most likely in the Trash, but `--undo` doesn't know about it: open the Trash in Finder, select it and choose **File > Put Back**. Then [update](#update) dupefind.

**"could not remove ... " or files went to the recovery folder instead of the Trash**
The Trash wasn't usable for that file (for example a drive with no Trash, or no permission). The summary and `dupefind --logs` show where the file went, and `dupefind --undo` still works. If a file couldn't be moved anywhere, it was left untouched.

**"could not delete ... Permission denied"**
The file is read-only or in use. Close any program using it, or change its
permissions, and run again. dupefind carries on with the other files.

**Mac: the installer says it removed an old alias**
Earlier setup instructions used a shell alias. The installer replaces it with
the real command and saves a backup of the file it edited (`.zshrc.dupefind-backup`).

### Getting Python

- **Mac:** run `xcode-select --install`, or download Python from <https://www.python.org/downloads/>.
- **Windows:** download it from <https://www.python.org/downloads/> and run the installer. The default options are fine.
- **Linux:** use your package manager, for example `sudo apt install python3`.

---

## Development

Run it straight from a clone, without installing:

```bash
PYTHONPATH=src python3 -m dupefind --help     # Mac/Linux
```
```powershell
$env:PYTHONPATH="src"; py -m dupefind --help  # Windows
```

Run the tests (they use only the standard library):

```bash
python3 -m unittest discover -s tests -v
```

Install in editable mode:

```bash
pip install -e .
```

GitHub Actions runs the tests on Linux, macOS and Windows with Python 3.9, 3.11
and 3.13, and also runs both installers on all three systems.

## License

MIT. See [LICENSE](LICENSE). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

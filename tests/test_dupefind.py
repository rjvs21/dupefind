import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dupefind import log as dupelog
from dupefind import trash as dupetrash
from dupefind.cli import format_size, main, parse_size
from dupefind.core import delete_duplicates, find_duplicates, plan_deletions
from dupefind.folders import find_duplicate_folders


_LOG_DIR = None


def setUpModule():
    """Send every test's log output to a throwaway file, never the real log."""
    global _LOG_DIR
    _LOG_DIR = tempfile.TemporaryDirectory()
    os.environ["DUPEFIND_LOG_FILE"] = os.path.join(_LOG_DIR.name, "state", "test.log")
    os.environ["XDG_DATA_HOME"] = os.path.join(_LOG_DIR.name, "xdg")
    # never touch the real Trash: use the portable freedesktop Trash on Linux, the recovery folder elsewhere
    os.environ["DUPEFIND_TRASH_BACKEND"] = "freedesktop" if sys.platform.startswith("linux") else "recovery"


def tearDownModule():
    for name in ("DUPEFIND_LOG_FILE", "XDG_DATA_HOME", "DUPEFIND_TRASH_BACKEND"):
        os.environ.pop(name, None)
    _LOG_DIR.cleanup()


def write(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class FindDuplicatesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_finds_identical_files(self):
        write(self.root, "a.txt", b"hello")
        write(self.root, "sub/b.txt", b"hello")
        write(self.root, "c.txt", b"world")
        groups = find_duplicates([str(self.root)])
        self.assertEqual(len(groups), 1)
        self.assertEqual({p.name for p in groups[0].paths}, {"a.txt", "b.txt"})
        self.assertEqual(groups[0].wasted, 5)

    def test_same_size_different_content_is_not_duplicate(self):
        write(self.root, "a", b"aaaa")
        write(self.root, "b", b"bbbb")
        self.assertEqual(find_duplicates([str(self.root)]), [])

    def test_large_files_differing_after_partial_hash(self):
        head = b"x" * (64 * 1024)
        write(self.root, "a", head + b"1")
        write(self.root, "b", head + b"2")
        write(self.root, "c", head + b"1")
        groups = find_duplicates([str(self.root)])
        self.assertEqual(len(groups), 1)
        self.assertEqual({p.name for p in groups[0].paths}, {"a", "c"})

    def test_min_size_and_exclude(self):
        write(self.root, "a.txt", b"hi")
        write(self.root, "b.txt", b"hi")
        write(self.root, "skip/c.txt", b"hi")
        self.assertEqual(find_duplicates([str(self.root)], min_size=10), [])
        groups = find_duplicates([str(self.root)], exclude=["skip"])
        self.assertEqual(len(groups[0].paths), 2)

    def test_hard_links_are_not_counted(self):
        original = write(self.root, "a", b"data")
        try:
            os.link(original, self.root / "b")
        except (OSError, NotImplementedError):
            self.skipTest("hard links not supported")
        self.assertEqual(find_duplicates([str(self.root)]), [])

    def test_empty_files_ignored_by_default(self):
        write(self.root, "a", b"")
        write(self.root, "b", b"")
        self.assertEqual(find_duplicates([str(self.root)]), [])


class CliTests(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(parse_size("500"), 500)
        self.assertEqual(parse_size("10k"), 10 * 1024)
        self.assertEqual(parse_size("1.5M"), int(1.5 * 1024**2))

    def test_format_size(self):
        self.assertEqual(format_size(512), "512 B")
        self.assertEqual(format_size(2048), "2.0 KB")

    def test_json_output_and_check_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "a", b"same")
            write(root, "b", b"same")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([tmp, "--json", "--check"])
            data = json.loads(out.getvalue())
            self.assertEqual(code, 1)
            self.assertEqual(len(data["groups"]), 1)
            self.assertEqual(data["total_wasted"], 4)

    def test_no_duplicates_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), "a", b"one")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([tmp, "--check"])
            self.assertEqual(code, 0)
            self.assertIn("No duplicates", out.getvalue())




class DeleteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_delete_with_yes_keeps_first_copy(self):
        a = write(self.root, "a", b"same")
        b = write(self.root, "sub/b", b"same")
        c = write(self.root, "c", b"other")
        code, out, _ = self.run_main(self.root, "--delete", "--yes")
        self.assertEqual(code, 0)
        self.assertTrue(a.exists())
        self.assertFalse(b.exists())
        self.assertTrue(c.exists())
        self.assertIn("Moved 1 file to the", out)

    def test_prompt_cancel_deletes_nothing(self):
        a = write(self.root, "a", b"same")
        b = write(self.root, "b", b"same")
        with mock.patch("dupefind.cli._confirm", return_value=False):
            code, out, _ = self.run_main(self.root, "--delete")
        self.assertEqual(code, 1)
        self.assertTrue(a.exists() and b.exists())
        self.assertIn("Nothing was changed", out)

    def test_prompt_yes_deletes(self):
        a = write(self.root, "a", b"same")
        b = write(self.root, "b", b"same")
        with mock.patch("builtins.input", return_value="yes"):
            code, _, _ = self.run_main(self.root, "--delete")
        self.assertEqual(code, 0)
        self.assertTrue(a.exists())
        self.assertFalse(b.exists())

    def test_eof_on_prompt_cancels(self):
        a = write(self.root, "a", b"same")
        b = write(self.root, "b", b"same")
        with mock.patch("builtins.input", side_effect=EOFError):
            code, _, _ = self.run_main(self.root, "--delete")
        self.assertEqual(code, 1)
        self.assertTrue(a.exists() and b.exists())

    def test_keep_newest_and_oldest(self):
        a = write(self.root, "a", b"same")
        b = write(self.root, "b", b"same")
        os.utime(a, (1000, 1000))
        os.utime(b, (2000, 2000))
        self.run_main(self.root, "--delete", "--yes", "--keep", "newest")
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())

        c = write(self.root, "c", b"same")
        os.utime(c, (500, 500))
        self.run_main(self.root, "--delete", "--yes", "--keep", "oldest")
        self.assertTrue(c.exists())
        self.assertFalse(b.exists())

    def test_never_deletes_last_copy(self):
        write(self.root, "a", b"same")
        write(self.root, "b", b"same")
        write(self.root, "c", b"same")
        self.run_main(self.root, "--delete", "--yes")
        remaining = [p for p in self.root.iterdir()]
        self.assertEqual(len(remaining), 1)

    def test_changed_files_are_skipped(self):
        keeper = write(self.root, "a", b"same")
        extra = write(self.root, "b", b"same")
        plan = plan_deletions(find_duplicates([str(self.root)]))
        extra.write_bytes(b"changed after scan")
        deleted, freed, errors = delete_duplicates(plan)
        self.assertEqual((deleted, freed), (0, 0))
        self.assertEqual(len(errors), 1)
        self.assertTrue(keeper.exists() and extra.exists())

    def test_same_size_edit_after_scan_is_not_deleted(self):
        write(self.root, "a", b"AAAA")
        extra = write(self.root, "b", b"AAAA")
        plan = plan_deletions(find_duplicates([str(self.root)]))
        extra.write_bytes(b"BBBB")  # same size, different content
        deleted, _, errors = delete_duplicates(plan)
        self.assertEqual(deleted, 0)
        self.assertEqual(len(errors), 1)
        self.assertEqual(extra.read_bytes(), b"BBBB")

    def test_hard_linked_duplicate_is_removed_completely(self):
        a = write(self.root, "a", b"same")
        h = self.root / "h"
        try:
            os.link(a, h)
        except (OSError, NotImplementedError):
            self.skipTest("hard links not supported")
        b = write(self.root, "b", b"same")
        os.utime(a, (1000, 1000))
        os.utime(b, (2000, 2000))
        out_code, out, _ = self.run_main(self.root, "--delete", "--yes", "--keep", "newest")
        self.assertEqual(out_code, 0)
        self.assertTrue(b.exists())
        self.assertFalse(a.exists())
        self.assertFalse(h.exists())  # the other name of the duplicate goes too
        self.assertIn("Moved 2 files to the", out)

    def test_overlapping_scan_roots_do_not_double_count(self):
        write(self.root, "a", b"same")
        write(self.root, "sub/b", b"same")
        groups = find_duplicates([str(self.root), str(self.root / "sub")])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0].paths), 2)
        code, _, _ = self.run_main(self.root, self.root / "sub", "--delete", "--yes")
        self.assertEqual(code, 0)

    def test_keep_and_yes_require_delete(self):
        for flag in (["--yes"], ["--keep", "newest"]):
            with self.assertRaises(SystemExit) as ctx:
                self.run_main(self.root, *flag)
            self.assertEqual(ctx.exception.code, 2)

    def test_delete_conflicts_with_json(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_main(self.root, "--delete", "--json")
        self.assertEqual(ctx.exception.code, 2)

    def test_no_duplicates_with_delete(self):
        write(self.root, "a", b"one")
        code, out, _ = self.run_main(self.root, "--delete", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("No duplicates", out)


class HelpTests(unittest.TestCase):
    def test_help_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            main(["help"])
        self.assertEqual(ctx.exception.code, 0)
        text = out.getvalue()
        self.assertIn("usage: dupefind", text)
        self.assertIn("--delete", text)
        self.assertIn("examples:", text)
        self.assertIn("--logs", text)
        for word in ("--undo", "--permanent", "Trash", "summary", "several folders"):
            self.assertIn(word, text)
        self.assertIn("Log file: " + os.environ["DUPEFIND_LOG_FILE"], text)


class RobustnessTests(unittest.TestCase):
    def test_interrupt_exits_cleanly(self):
        err = io.StringIO()
        with mock.patch("dupefind.cli.find_duplicates", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stderr(err):
            code = main(["."])
        self.assertEqual(code, 130)
        self.assertIn("Interrupted", err.getvalue())

    def test_unencodable_file_name_does_not_crash(self):
        # A name with bytes that aren't valid UTF-8, as found in old archives.
        if os.name == "nt":
            self.skipTest("not applicable on Windows")
        with tempfile.TemporaryDirectory() as tmp:
            root = os.fsencode(tmp)
            for name in (b"caf\xe9.txt", b"plain.txt"):
                try:
                    with open(os.path.join(root, name), "wb") as fh:
                        fh.write(b"same")
                except OSError:
                    self.skipTest("this file system only allows valid UTF-8 names")  # macOS
            raw = io.BytesIO()
            out = io.TextIOWrapper(raw, encoding="utf-8", errors="strict")
            with mock.patch("sys.stdout", out):
                code = main([tmp])
            out.flush()
            self.assertEqual(code, 0)
            self.assertIn(b"plain.txt", raw.getvalue())
            self.assertIn(b"caf\\udce9.txt", raw.getvalue())


class LogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "data"
        self.root.mkdir()
        self.logfile = Path(self._tmp.name) / "activity.log"
        env = mock.patch.dict(os.environ, {"DUPEFIND_LOG_FILE": str(self.logfile)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._tmp.cleanup)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_scan_is_logged(self):
        write(self.root, "a", b"same")
        write(self.root, "b", b"same")
        self.run_main(self.root)
        text = self.logfile.read_text(encoding="utf-8")
        self.assertIn("RUN", text)
        self.assertIn("SCAN", text)
        self.assertIn("1 duplicate group(s)", text)

    def test_every_deletion_is_logged(self):
        write(self.root, "a", b"same")
        b = write(self.root, "b", b"same")
        self.run_main(self.root, "--delete", "--yes")
        lines = self.logfile.read_text(encoding="utf-8").splitlines()
        deletes = [ln for ln in lines if "  TRASH " in ln or "  MOVE " in ln]
        self.assertEqual(len(deletes), 1)
        self.assertIn(str(b), deletes[0])
        self.assertIn("identical to kept", deletes[0])
        self.assertIn("sha256:", deletes[0])
        self.assertTrue(any("  DONE " in ln and "removed=1" in ln for ln in lines))

    def test_cancel_is_logged(self):
        write(self.root, "a", b"same")
        write(self.root, "b", b"same")
        with mock.patch("dupefind.cli._confirm", return_value=False):
            self.run_main(self.root, "--delete")
        text = self.logfile.read_text(encoding="utf-8")
        self.assertIn("CANCEL", text)
        self.assertNotIn("  TRASH ", text)

    def test_interrupt_is_logged(self):
        with mock.patch("dupefind.cli.find_duplicates", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stderr(io.StringIO()):
            code = main([str(self.root)])
        self.assertEqual(code, 130)
        self.assertIn("INTERRUPT", self.logfile.read_text(encoding="utf-8"))

    def test_logs_command_shows_the_log(self):
        write(self.root, "a", b"same")
        write(self.root, "b", b"same")
        self.run_main(self.root, "--delete", "--yes")
        code, out, _ = self.run_main("--logs")
        self.assertEqual(code, 0)
        self.assertIn(str(self.logfile), out)
        self.assertRegex(out, "  (TRASH|MOVE) ")  # MOVE where the tests use the recovery folder
        self.assertIn("DONE", out)

    def test_logs_command_with_no_log_yet(self):
        code, out, _ = self.run_main("--logs")
        self.assertEqual(code, 0)
        self.assertIn("No log yet", out)
        self.assertFalse(self.logfile.exists())  # viewing the log doesn't create it

    def test_logs_does_not_log_itself(self):
        write(self.root, "a", b"same")
        self.run_main(self.root)
        before = self.logfile.read_text(encoding="utf-8")
        self.run_main("--logs")
        self.assertEqual(self.logfile.read_text(encoding="utf-8"), before)

    def test_lines_limit(self):
        self.logfile.write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
        _, out, _ = self.run_main("--logs", "--lines", "3")
        self.assertIn("line 10", out)
        self.assertIn("line 8", out)
        self.assertNotIn("line 7\n", out)
        self.assertIn("Showing the last 3 of 10 lines", out)
        _, out, _ = self.run_main("--logs", "--lines", "0")
        self.assertIn("line 1\n", out)
        self.assertNotIn("Showing the last", out)

    def test_logs_flag_conflicts(self):
        for extra in (["--delete"], ["--json"], ["--check"], [str(self.root)]):
            with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
                main(["--logs"] + extra)
            self.assertEqual(ctx.exception.code, 2)
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
            main(["--lines", "5"])
        self.assertEqual(ctx.exception.code, 2)

    def test_unwritable_log_never_breaks_the_tool(self):
        blocker = Path(self._tmp.name) / "blocker"
        blocker.write_text("i am a file, not a folder")
        write(self.root, "a", b"same")
        b = write(self.root, "b", b"same")
        with mock.patch.dict(os.environ, {"DUPEFIND_LOG_FILE": str(blocker / "sub" / "x.log")}):
            self.assertEqual(self.run_main(self.root)[0], 0)
            code, out, err = self.run_main(self.root, "--delete", "--yes")
        if dupetrash.backend_name() == "recovery":
            # The recovery folder lives next to the log, so it is unusable too:
            # the file must stay where it is and be reported.
            self.assertEqual(code, 1)
            self.assertTrue(b.exists())
            self.assertIn("could not remove", err)
        else:
            self.assertEqual(code, 0)
            self.assertIn("Moved 1 file to the", out)

    def test_log_rotates_when_large(self):
        self.logfile.write_text("old entry\n" * 50, encoding="utf-8")
        write(self.root, "a", b"same")
        with mock.patch.object(dupelog, "MAX_BYTES", 100):
            self.run_main(self.root)
        rotated = self.logfile.with_name(self.logfile.name + ".1")
        self.assertTrue(rotated.exists())
        self.assertIn("old entry", rotated.read_text(encoding="utf-8"))
        self.assertNotIn("old entry", self.logfile.read_text(encoding="utf-8"))

    def test_file_name_with_newline_stays_on_one_log_line(self):
        if os.name == "nt":
            self.skipTest("newlines are not allowed in Windows file names")
        write(self.root, "we\nird", b"same")
        write(self.root, "b", b"same")
        self.run_main(self.root, "--delete", "--yes", "--keep", "oldest")
        for line in self.logfile.read_text(encoding="utf-8").splitlines():
            self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d  ")


class TrashTestBase(unittest.TestCase):
    """Each test gets its own folders, log, undo history, recovery folder and Trash."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "data"
        self.root.mkdir()
        self.state = base / "state"
        self.xdg = base / "xdg"
        patch = mock.patch.dict(os.environ, {
            "DUPEFIND_LOG_FILE": str(self.state / "dupefind.log"),
            "XDG_DATA_HOME": str(self.xdg),
        })
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self._tmp.cleanup)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main([str(a) for a in args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def make_pair(self, a="a", b="b", data=b"same"):
        return write(self.root, a, data), write(self.root, b, data)


@unittest.skipUnless(sys.platform.startswith("linux"), "freedesktop Trash is Linux-specific")
class FreedesktopTrashTests(TrashTestBase):
    def test_file_goes_to_trash_not_deleted(self):
        a, b = self.make_pair()
        code, out, _ = self.run_main(self.root, "--delete", "--yes")
        self.assertEqual(code, 0)
        self.assertTrue(a.exists())
        self.assertFalse(b.exists())
        self.assertEqual((self.xdg / "Trash" / "files" / "b").read_bytes(), b"same")
        self.assertIn("Moved 1 file to the Trash", out)
        self.assertIn("dupefind --undo", out)

    def test_trashinfo_is_valid_and_encodes_the_path(self):
        write(self.root, "my photo.jpg", b"same")
        write(self.root, "z.jpg", b"same")
        self.run_main(self.root, "--delete", "--yes", "--keep", "oldest")
        infos = list((self.xdg / "Trash" / "info").glob("*.trashinfo"))
        self.assertEqual(len(infos), 1)
        text = infos[0].read_text()
        self.assertTrue(text.startswith("[Trash Info]\n"))
        self.assertRegex(text, r"DeletionDate=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")
        path_line = [ln for ln in text.splitlines() if ln.startswith("Path=")][0]
        self.assertNotIn(" ", path_line)  # spaces are percent-encoded

    def test_same_name_in_trash_does_not_collide(self):
        for round_no in range(3):
            self.make_pair("keep", "dup", data=b"round%d" % round_no)
            self.run_main(self.root, "--delete", "--yes")
            write(self.root, "keep", b"x%d" % round_no)  # make room for the next round
            os.remove(self.root / "keep")
        files = sorted(p.name for p in (self.xdg / "Trash" / "files").iterdir())
        self.assertEqual(len(files), 3)
        self.assertEqual(len(list((self.xdg / "Trash" / "info").iterdir())), 3)

    def test_undo_restores_file_and_cleans_the_trash(self):
        a, b = self.make_pair()
        self.run_main(self.root, "--delete", "--yes")
        code, out, _ = self.run_main("--undo")
        self.assertEqual(code, 0)
        self.assertEqual(b.read_bytes(), b"same")
        self.assertEqual(list((self.xdg / "Trash" / "files").iterdir()), [])
        self.assertEqual(list((self.xdg / "Trash" / "info").iterdir()), [])
        self.assertIn("restored", out)
        self.assertIn("Restored  1 of 1", out)

    def test_undo_never_overwrites_a_file_that_is_now_in_the_way(self):
        a, b = self.make_pair()
        self.run_main(self.root, "--delete", "--yes")
        write(self.root, "b", b"something new")
        code, out, _ = self.run_main("--undo")
        self.assertEqual(code, 1)
        self.assertEqual(b.read_bytes(), b"something new")
        self.assertIn("already exists", out)
        self.assertTrue((self.xdg / "Trash" / "files" / "b").exists())  # still safe in the Trash

    def test_undo_when_trash_was_emptied(self):
        self.make_pair()
        self.run_main(self.root, "--delete", "--yes")
        os.remove(self.xdg / "Trash" / "files" / "b")
        code, out, _ = self.run_main("--undo")
        self.assertEqual(code, 1)
        self.assertIn("no longer in the Trash", out)
        _, out2, _ = self.run_main("--undo")  # not stuck on it forever
        self.assertIn("Nothing to undo", out2)

    def test_undo_goes_back_one_deletion_at_a_time(self):
        a1, b1 = self.make_pair("a1", "b1", b"first")
        self.run_main(self.root, "--delete", "--yes")
        a2, b2 = self.make_pair("a2", "b2", b"second")
        self.run_main(self.root, "--delete", "--yes")
        _, out, _ = self.run_main("--undo")
        self.assertTrue(b2.exists())
        self.assertFalse(b1.exists())
        self.assertIn("run dupefind --undo again", out)
        self.run_main("--undo")
        self.assertTrue(b1.exists())
        _, out, _ = self.run_main("--undo")
        self.assertIn("Nothing to undo", out)

    def test_nothing_to_undo(self):
        code, out, _ = self.run_main("--undo")
        self.assertEqual(code, 0)
        self.assertIn("Nothing to undo", out)

    def test_permanent_skips_the_trash_and_cannot_be_undone(self):
        a, b = self.make_pair()
        code, out, _ = self.run_main(self.root, "--delete", "--yes", "--permanent")
        self.assertEqual(code, 0)
        self.assertFalse(b.exists())
        self.assertFalse((self.xdg / "Trash").exists())
        self.assertIn("Permanently deleted 1 file", out)
        _, out, _ = self.run_main("--undo")
        self.assertIn("Nothing to undo", out)

    def test_permanent_plan_warns_clearly(self):
        self.make_pair()
        with mock.patch("dupefind.cli._confirm", return_value=False):
            _, out, _ = self.run_main(self.root, "--delete", "--permanent")
        self.assertIn("PERMANENTLY", out)
        self.assertIn("cannot be undone", out)

    def test_if_the_trash_fails_files_go_to_the_recovery_folder(self):
        a, b = self.make_pair()
        with mock.patch.object(dupetrash, "_trash_freedesktop_one", side_effect=OSError("trash is read-only")):
            code, out, _ = self.run_main(self.root, "--delete", "--yes")
        self.assertEqual(code, 0)
        self.assertFalse(b.exists())
        recovered = list((self.state / "recovery").rglob("b"))
        self.assertEqual(len(recovered), 1)
        self.assertIn("recovery folder", out)
        _, out, _ = self.run_main("--undo")
        self.assertEqual(b.read_bytes(), b"same")

    def test_a_file_is_never_deleted_when_every_method_fails(self):
        a, b = self.make_pair()
        with mock.patch.object(dupetrash, "_trash_freedesktop_one", side_effect=OSError("no trash")), \
                mock.patch.object(dupetrash.shutil, "move", side_effect=OSError("no space left")):
            code, out, err = self.run_main(self.root, "--delete", "--yes")
        self.assertEqual(code, 1)
        self.assertTrue(a.exists())
        self.assertTrue(b.exists())
        self.assertEqual(b.read_bytes(), b"same")
        self.assertIn("could not remove", err)
        self.assertIn("No files were moved", out)

    def test_scans_skip_trash_and_recovery_folders(self):
        self.make_pair()
        self.run_main(self.root, "--delete", "--yes")
        write(self.root, ".Trash-1000/files/old", b"same")      # a volume Trash inside the scanned folder
        write(self.root, "$RECYCLE.BIN/old", b"same")
        code, out, _ = self.run_main(self.root)
        self.assertIn("No duplicates found", out)

    def test_explicitly_scanning_a_trash_folder_is_allowed(self):
        write(self.root, ".Trash/a", b"same")
        write(self.root, ".Trash/b", b"same")
        _, out, _ = self.run_main(self.root / ".Trash")
        self.assertIn("Group 1", out)

    def test_round_trip_restores_everything_exactly(self):
        for i in range(6):
            write(self.root, f"d{i % 2}/f{i}", b"dup-content")
        write(self.root, "unique", b"only one of me")
        before = sorted((str(p.relative_to(self.root)), p.read_bytes()) for p in self.root.rglob("*") if p.is_file())
        self.run_main(self.root, "--delete", "--yes", "--keep", "newest")
        mid = [p for p in self.root.rglob("*") if p.is_file()]
        self.assertEqual(len(mid), 2)  # one copy + the unique file
        self.run_main("--undo")
        after = sorted((str(p.relative_to(self.root)), p.read_bytes()) for p in self.root.rglob("*") if p.is_file())
        self.assertEqual(before, after)

    def test_a_different_filesystem_uses_that_volumes_own_trash(self):
        shm = Path("/dev/shm")
        if not shm.is_dir() or not os.access(shm, os.W_OK) or os.stat(shm).st_dev == os.stat(self.root).st_dev:
            self.skipTest("no second filesystem available")
        folder = Path(tempfile.mkdtemp(dir=shm))
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        write(folder, "a", b"same")
        victim = write(folder, "b", b"same")
        code, out, _ = self.run_main(folder, "--delete", "--yes")
        self.assertEqual(code, 0)
        self.assertFalse(victim.exists())
        self.assertFalse((self.xdg / "Trash" / "files" / "b").exists())  # not copied across devices
        top = dupetrash._mount_point(folder / "a")
        uid_trash = top / f".Trash-{os.getuid()}"
        self.addCleanup(lambda: __import__("shutil").rmtree(uid_trash, ignore_errors=True))
        self.assertTrue((uid_trash / "files" / "b").exists())
        info = (uid_trash / "info" / "b.trashinfo").read_text()
        self.assertIn("Path=" + str(victim.relative_to(top)), info)  # relative to the volume, per the spec
        self.run_main("--undo")
        self.assertTrue(victim.exists())


class CommandLineRulesTests(TrashTestBase):
    def test_undo_conflicts(self):
        for extra in (["--delete"], ["--json"], ["--check"], ["--permanent"], ["--logs"], [str(self.root)]):
            code, _, _ = self.run_main("--undo", *extra)
            self.assertEqual(code, 2, extra)

    def test_permanent_requires_delete(self):
        code, _, err = self.run_main(self.root, "--permanent")
        self.assertEqual(code, 2)
        self.assertIn("only work together with --delete", err)

    def test_plan_names_the_trash(self):
        self.make_pair()
        with mock.patch("dupefind.cli._confirm", return_value=False):
            _, out, _ = self.run_main(self.root, "--delete")
        self.assertIn("will be moved to the", out)
        self.assertIn("TRASH", out)
        self.assertIn("dupefind --undo", out)


class SummaryTests(TrashTestBase):
    def test_scan_summary_for_several_folders(self):
        photos, backup = self.root / "photos", self.root / "backup"
        write(photos, "a.jpg", b"holiday")
        write(backup, "a-copy.jpg", b"holiday")
        write(photos, "b.jpg", b"unique")
        write(photos, "c.jpg", b"local-dup")
        write(photos, "d.jpg", b"local-dup")
        _, out, _ = self.run_main(photos, backup)
        self.assertIn("Summary", out)
        self.assertIn("Folders scanned", out)
        self.assertIn(str(photos), out)
        self.assertIn(str(backup), out)
        self.assertIn("Files checked", out)
        self.assertIn("5", out)
        self.assertIn("Duplicate groups   2", out)
        self.assertIn("Across folders", out)
        self.assertIn("1 of those group has copies in more than one folder", out)
        self.assertIn("Space reclaimable", out)

    def test_scan_summary_for_one_folder(self):
        self.make_pair()
        _, out, _ = self.run_main(self.root)
        self.assertIn("Folder scanned", out)
        self.assertNotIn("Across folders", out)

    def test_summary_when_nothing_is_found(self):
        write(self.root, "only", b"one")
        _, out, _ = self.run_main(self.root)
        self.assertIn("No duplicates found.", out)
        self.assertIn("Summary", out)

    def test_json_contains_the_summary(self):
        a, b = write(self.root / "x", "a", b"same"), write(self.root / "y", "b", b"same")
        _, out, _ = self.run_main(self.root / "x", self.root / "y", "--json")
        data = json.loads(out)
        summary = data["summary"]
        self.assertEqual(summary["files_checked"], 2)
        self.assertEqual(summary["duplicate_groups"], 1)
        self.assertEqual(summary["extra_copies"], 1)
        self.assertEqual(summary["cross_folder_groups"], 1)
        self.assertEqual(len(summary["folders"]), 2)
        self.assertEqual(data["total_wasted"], 4)  # existing keys unchanged

    def test_delete_summary(self):
        self.make_pair()
        _, out, _ = self.run_main(self.root, "--delete", "--yes")
        for text in ("Summary", "Size", "will be freed when you empty the", "Undo", "dupefind --undo"):
            self.assertIn(text, out)

    def test_scan_summary_overlapping_folders_counts_each_file_once(self):
        write(self.root, "a", b"same")
        write(self.root / "sub", "b", b"same")
        _, out, _ = self.run_main(self.root, self.root / "sub")
        self.assertIn("Files checked      2", out)


class FolderTests(TrashTestBase):
    def tree(self, *folders, files=(("a.txt", b"alpha"), ("sub/b.txt", b"beta"))):
        for folder in folders:
            for name, data in files:
                write(self.root / folder, name, data)

    def find(self, *roots, **kwargs):
        groups = find_duplicate_folders([str(r) for r in roots or (self.root,)], **kwargs)
        return [[p.relative_to(self.root).as_posix() for p in g.paths] for g in groups]

    def test_root_level_folder_matches_a_nested_one(self):
        self.tree("Photos", "aaa/deep/er/Pictures")
        write(self.root, "aaa/other.txt", b"other")
        # shallowest first, and the shared "sub" folders are not repeated
        self.assertEqual(self.find(), [["Photos", "aaa/deep/er/Pictures"]])

    def test_any_difference_means_no_match(self):
        self.tree("one")
        for name, data in (("extra.txt", b""), ("a.txt", b"ALPHA"), ("a.txt", b"longer than before")):
            with self.subTest(name=name, data=data):
                self.tree("x/two")
                changed = write(self.root, f"x/two/{name}", data)
                self.assertEqual(self.find(), [["one/sub", "x/two/sub"]])
                changed.unlink()

    def test_renamed_file_or_empty_subfolder_means_no_match(self):
        self.tree("one", files=[("a", b"same")])
        self.tree("two", files=[("b", b"same")])
        self.tree("three", files=[("a", b"same")])
        (self.root / "three" / "empty").mkdir()
        self.assertEqual(self.find(), [])

    def test_folder_with_a_copy_of_itself_inside(self):
        for inner in ("Photos/Photos", "Photos/old/2020/Photos"):
            with self.subTest(inner=inner), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.tree("Photos", inner)
                group, = find_duplicate_folders([tmp])
                self.assertEqual(group.paths[0], self.root / "Photos")
                self.assertEqual(len(group.paths), 2)
                self.assertEqual(group.outer, (self.root / "Photos",))
                self.assertEqual((group.size, group.files, group.wasted), (9, 2, 9))

    def test_several_levels_of_self_nesting(self):
        self.tree("P", "P/P", "P/P/P")
        self.assertEqual(self.find(), [["P", "P/P", "P/P/P"]])

    def test_scanned_folder_itself_can_match(self):
        self.tree("one", "two", "one/copy")
        self.assertEqual(self.find(self.root / "one"), [["one", "one/copy"]])
        self.assertEqual(self.find(self.root / "two", self.root / "one" / "copy"), [["two", "one/copy"]])

    def test_overlapping_folders_are_scanned_once(self):
        self.tree("one", "x/two")
        self.assertEqual(self.find(self.root / "one", self.root), [["one", "x/two"]])
        self.assertEqual(self.find(self.root / "one", self.root / "one"), [])

    def test_repeats_inside_a_copy_are_reported_once_and_not_double_counted(self):
        for top in ("A", "B"):
            self.tree(f"{top}/s", f"{top}/t")
        groups = find_duplicate_folders([str(self.root)])
        self.assertEqual(self.find(), [["A", "B"], ["A/s", "A/t"]])
        self.assertEqual(sum(g.wasted for g in groups), 27)

    def test_min_size_is_the_folder_total(self):
        self.tree("one", "two")
        self.assertEqual(self.find(min_size=9), [["one", "two"]])
        self.assertEqual(self.find(min_size=10), [])

    def test_exclude(self):
        self.tree("one", "two")
        write(self.root, "one/.DS_Store", b"x")
        self.assertEqual(self.find(exclude=[".DS_Store"]), [["one", "two"]])

    def test_unreadable_file_means_no_match(self):
        self.tree("one", "two", files=[("a", b"same")])
        with mock.patch("dupefind.folders._hash", side_effect=PermissionError):
            self.assertEqual(self.find(), [])

    def test_hard_linked_folders_are_not_reported(self):
        self.tree("one", files=[("a", b"data")])
        (self.root / "two").mkdir()
        try:
            os.link(self.root / "one/a", self.root / "two/a")
        except (OSError, NotImplementedError):
            self.skipTest("hard links not supported")
        self.assertEqual(self.find(), [])

    def test_symlinks_are_compared_not_followed(self):
        self.tree("one", "two")
        try:
            os.symlink("sub", self.root / "one/link", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not supported")
        self.assertEqual(self.find(), [["one/sub", "two/sub"]])
        os.symlink("sub", self.root / "two/link", target_is_directory=True)
        self.assertEqual(self.find(), [["one", "two"]])

    def test_only_lookalike_folders_are_read(self):
        self.tree("one", files=[("a", b"same")])
        self.tree("two", files=[("b", b"same")])
        with mock.patch("dupefind.folders._hash") as hashed:
            self.find()
        hashed.assert_not_called()

    def test_command_line(self):
        self.tree("Photos", "Photos/Photos")
        code, out, _ = self.run_main(self.root, "--folders", "--check")
        self.assertEqual(code, 1)
        self.assertIn("2 identical folders, 2 files, 9 B each (9 B wasted)", out)
        self.assertIn("(has a copy of itself nested inside)", out)
        self.assertIn("Duplicate folders  1 group (1 extra copy)", out)
        self.assertNotIn("--delete", out)
        _, out, _ = self.run_main(self.root, "--folders", "--json")
        group, = json.loads(out)["groups"]
        self.assertEqual(group["contains_nested_copy"], [str(self.root / "Photos")])
        self.assertEqual(group["files"], 2)

    def test_conflicts_and_nothing_found(self):
        self.assertEqual(self.run_main(self.root, "--folders", "--delete")[0], 2)
        self.assertEqual(self.run_main("--undo", "--folders")[0], 2)
        self.assertIn("No duplicate folders found.", self.run_main(self.root, "--folders")[1])


class SystemBackendLogicTests(TrashTestBase):
    """The macOS and Windows methods can only run on those systems, so their
    parsing, verification and fallback logic is tested here with simulated replies."""

    def remover(self, backend):
        return mock.patch.dict(os.environ, {"DUPEFIND_TRASH_BACKEND": backend})

    def test_macos_success_is_parsed(self):
        a, b = self.make_pair()

        def fake_run(cmd, **kwargs):
            paths = cmd[5:]
            for p in paths:
                os.remove(p)
            lines = "\n".join("OK\t/Users/x/.Trash/" + os.path.basename(p) for p in paths)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=lines + "\n")  # osascript may use stderr

        with self.remover("macos"), mock.patch.object(dupetrash.subprocess, "run", side_effect=fake_run):
            outcomes = list(dupetrash.TrashRemover().remove([b]))
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0].ok)
        self.assertEqual(outcomes[0].kind, "macos-trash")
        self.assertEqual(outcomes[0].location, "/Users/x/.Trash/b")

    def test_macos_error_falls_back_to_recovery_without_deleting(self):
        a, b = self.make_pair()
        reply = subprocess.CompletedProcess([], 0, stdout="ERR\toperation not permitted\n", stderr="")
        with self.remover("macos"), mock.patch.dict(os.environ, {"HOME": str(self.root / "nohome"), "USERPROFILE": str(self.root / "nohome")}), \
                mock.patch.object(dupetrash.subprocess, "run", return_value=reply):
            outcomes = list(dupetrash.TrashRemover().remove([b]))
        self.assertTrue(outcomes[0].ok)
        self.assertEqual(outcomes[0].kind, "recovery")
        self.assertEqual(Path(outcomes[0].location).read_bytes(), b"same")

    def test_macos_unreadable_reply_is_not_trusted(self):
        a, b = self.make_pair()
        reply = subprocess.CompletedProcess([], 0, stdout="something unexpected\n", stderr="")
        with self.remover("macos"), mock.patch.dict(os.environ, {"HOME": str(self.root / "nohome"), "USERPROFILE": str(self.root / "nohome")}), \
                mock.patch.object(dupetrash.subprocess, "run", return_value=reply):
            outcomes = list(dupetrash.TrashRemover().remove([b]))
        self.assertEqual(outcomes[0].kind, "recovery")

    def test_macos_osascript_missing_falls_back(self):
        a, b = self.make_pair()
        with self.remover("macos"), mock.patch.dict(os.environ, {"HOME": str(self.root / "nohome"), "USERPROFILE": str(self.root / "nohome")}), \
                mock.patch.object(dupetrash.subprocess, "run", side_effect=FileNotFoundError("osascript")):
            outcomes = list(dupetrash.TrashRemover().remove([b]))
        self.assertEqual(outcomes[0].kind, "recovery")

    def test_macos_success_claim_is_verified(self):
        a, b = self.make_pair()
        reply = subprocess.CompletedProcess([], 0, stdout="OK\t/Users/x/.Trash/b\n", stderr="")  # but nothing moved
        with self.remover("macos"), mock.patch.object(dupetrash.subprocess, "run", return_value=reply):
            outcomes = list(dupetrash.TrashRemover().remove([b]))
        self.assertEqual(outcomes[0].kind, "recovery")  # not believed, so the safety net was used
        self.assertFalse(b.exists())

    def test_macos_manual_move_into_home_trash(self):
        a, b = self.make_pair()
        home = Path(self._tmp.name) / "home"
        (home / ".Trash").mkdir(parents=True)
        reply = subprocess.CompletedProcess([], 1, stdout="", stderr="no")
        with self.remover("macos"), mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}), \
                mock.patch.object(dupetrash.subprocess, "run", return_value=reply):
            outcomes = list(dupetrash.TrashRemover().remove([b]))
        self.assertEqual(outcomes[0].kind, "macos-trash")
        self.assertEqual((home / ".Trash" / "b").read_bytes(), b"same")

    def test_macos_moved_file_is_recorded_even_if_the_reply_is_lost(self):
        home = Path(self._tmp.name) / "home"
        (home / ".Trash").mkdir(parents=True)
        for reply in ("", "ERR\tunknown error\n"):
            with self.subTest(reply=reply):
                a, b = self.make_pair()
                trashed = home / ".Trash" / "b 12.34.56"

                def fake_run(cmd, **kwargs):
                    os.rename(cmd[5], trashed)
                    return subprocess.CompletedProcess(cmd, -11, stdout=reply, stderr="")

                with self.remover("macos"), \
                        mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}), \
                        mock.patch.object(dupetrash.subprocess, "run", side_effect=fake_run):
                    code, out, _ = self.run_main(self.root, "--delete", "--yes")
                    self.assertEqual(code, 0)
                    self.assertIn("Moved 1 file to the Trash", out)
                    self.assertFalse(b.exists())
                    self.assertEqual(self.run_main("--undo")[0], 0)
                self.assertEqual(b.read_bytes(), b"same")

    def test_macos_moved_file_that_cannot_be_located_needs_put_back(self):
        a, b = self.make_pair()
        with self.remover("macos"), \
                mock.patch.object(dupetrash.subprocess, "run", side_effect=lambda cmd, **kw: os.remove(cmd[5]) or
                                  subprocess.CompletedProcess(cmd, -11, stdout="", stderr="")):
            outcome, = dupetrash.TrashRemover().remove([b])
        self.assertEqual((outcome.ok, outcome.kind, outcome.location), (True, "macos-trash", ""))

    def test_macos_file_that_had_already_vanished(self):
        reply = subprocess.CompletedProcess([], 0, stdout="ERR\tno such file\n", stderr="")
        with self.remover("macos"), mock.patch.object(dupetrash.subprocess, "run", return_value=reply):
            outcome, = dupetrash.TrashRemover().remove([self.root / "missing"])
        self.assertEqual(outcome.kind, "gone")

    def test_windows_results_are_matched_by_position(self):
        a, b = self.make_pair()
        c, d = self.make_pair("c", "d", b"other")

        def fake_run(cmd, **kwargs):
            listing = Path(cmd[-1]).read_text(encoding="utf-8").splitlines()
            os.remove(listing[0])  # first succeeds, second is refused
            return subprocess.CompletedProcess(cmd, 0, stdout="OK\t0\nERR\t1\tAccess is denied\n", stderr="")

        with self.remover("windows"), mock.patch.object(dupetrash.subprocess, "run", side_effect=fake_run):
            outcomes = list(dupetrash.TrashRemover().remove([b, d]))
        self.assertEqual(outcomes[0].kind, "windows-bin")
        self.assertEqual(outcomes[1].kind, "recovery")  # refused by the Recycle Bin, saved by the fallback
        self.assertFalse(b.exists())
        self.assertFalse(d.exists())

    def test_windows_no_answer_falls_back(self):
        a, b = self.make_pair()
        with self.remover("windows"), mock.patch.object(dupetrash.subprocess, "run", side_effect=OSError("no powershell")):
            outcomes = list(dupetrash.TrashRemover().remove([b]))
        self.assertEqual(outcomes[0].kind, "recovery")

    def test_windows_item_needs_a_manual_restore(self):
        status, message = dupetrash.restore_item({"original": str(self.root / "b"), "kind": "windows-bin", "location": ""})
        self.assertEqual(status, "manual")
        self.assertIn("Recycle Bin", message)

    def test_labels(self):
        with self.remover("windows"):
            self.assertEqual(dupetrash.destination_label(), "Recycle Bin")
        with self.remover("macos"):
            self.assertEqual(dupetrash.destination_label(), "Trash")


class RecoveryFolderTests(TrashTestBase):
    def test_recovery_backend_round_trip(self):
        a, b = self.make_pair()
        with mock.patch.dict(os.environ, {"DUPEFIND_TRASH_BACKEND": "recovery"}):
            code, out, _ = self.run_main(self.root, "--delete", "--yes")
            self.assertEqual(code, 0)
            self.assertFalse(b.exists())
            self.assertIn("Recovery folder", out)
            code, _, _ = self.run_main("--undo")
        self.assertEqual(code, 0)
        self.assertEqual(b.read_bytes(), b"same")


if __name__ == "__main__":
    unittest.main()

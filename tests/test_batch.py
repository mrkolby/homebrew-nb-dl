import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from nb_dl import cli


class BatchTests(unittest.TestCase):
    def test_continues_after_failure_and_summarizes_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "links.txt"
            path.write_text("\ufeff# Notes\n\nwww.nb.no/items/test?page=2#keep\n invalid \nurn:nbn:no-example\n", encoding="utf-8")

            with patch.object(sys, "argv", ["nb-dl", "--batch-file", str(path), "--dry-run"]), patch.object(
                cli, "run_item", side_effect=[0, 6, 0]
            ) as run_item, redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(), 6)

            self.assertEqual([call.args[0].item for call in run_item.call_args_list], [
                "www.nb.no/items/test?page=2#keep", "invalid", "urn:nbn:no-example",
            ])
            self.assertTrue(all(call.args[0].dry_run for call in run_item.call_args_list))
            self.assertIn("Succeeded on lines 3, 5", output.getvalue())
            self.assertIn("Failed on line 4", output.getvalue())

    def test_keyboard_interrupt_stops_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "links.txt"
            path.write_text("one\ntwo\n", encoding="utf-8")
            with patch.object(sys, "argv", ["nb-dl", "--batch-file", str(path)]), patch.object(
                cli, "run_item", side_effect=KeyboardInterrupt
            ) as run_item, redirect_stderr(io.StringIO()) as error:
                self.assertEqual(cli.main(), 130)
                run_item.assert_called_once()
            self.assertIn("Download cancelled.", error.getvalue())

    def test_rejects_single_item_and_shared_output_paths(self):
        for extra in (["some-item"], ["-o", "output.pdf"], ["--image-dir", "pages"]):
            with self.subTest(extra=extra), patch.object(
                sys, "argv", ["nb-dl", "--batch-file", "links.txt", *extra]
            ), redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as raised:
                cli.main()
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("--batch-file", error.getvalue())

    def test_unreadable_or_empty_list_returns_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "empty.txt"
            file.write_text("# only a comment\n\n", encoding="utf-8")
            for path, message in [(file, "No items"), (root / "missing.txt", "Could not read batch file")]:
                with patch.object(sys, "argv", ["nb-dl", "--batch-file", str(path)]), redirect_stderr(
                    io.StringIO()
                ) as error:
                    self.assertEqual(cli.main(), 6)
                self.assertIn(message, error.getvalue())

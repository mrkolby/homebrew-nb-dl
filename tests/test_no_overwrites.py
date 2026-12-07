import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from nb_dl import cli, core


class NoOverwriteTests(unittest.TestCase):
    def test_existing_output_skips_without_downloading(self):
        with tempfile.TemporaryDirectory() as tmp:
            for output_format in ("pdf", "cbz", "images", "markdown", "nb-ocr"):
                with self.subTest(output_format=output_format):
                    path = Path(tmp) / output_format
                    path.write_text("original")
                    item = core.ResolvedItem("0" * 32, "Test", "", {}, [])
                    request = core.DownloadRequest(item.item_id, output_format=output_format, no_overwrites=True)
                    plan = core.DownloadPlan(request, item, [], path)
                    with patch.object(core, "download_page_image", side_effect=AssertionError), self.assertRaises(
                        core.OutputExists
                    ):
                        core.download_from_plan(plan)
                    self.assertEqual(path.read_text(), "original")

    def test_existing_output_appearing_during_export_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new.pdf"
            with self.assertRaises(core.OutputExists), core.output_file_path(path, no_overwrites=True) as staging:
                staging.write_text("download")
                path.write_text("winner")
            self.assertEqual(path.read_text(), "winner")
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    def test_cli_skip_is_success(self):
        with patch.object(sys, "argv", ["nb-dl", "0" * 32, "--no-overwrites"]), patch.object(
            cli, "build_download_plan", side_effect=core.OutputExists(Path("existing.pdf"))
        ), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(), 0)
        self.assertIn("Skipped existing output", output.getvalue())

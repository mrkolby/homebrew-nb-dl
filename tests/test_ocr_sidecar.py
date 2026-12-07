import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from nb_dl import cli, core


ITEM_ID = "0000004ee44611385504a9d4f0639552"


class OcrSidecarTests(unittest.TestCase):
    def run_export(self, root, *args, ocr=("Avissak", None)):
        target = root / "test.pdf"
        pages = [core.PageImage(i, str(i), [], None, None, None) for i in range(1, 4)]
        item = core.ResolvedItem(ITEM_ID, "Salten", "", {}, pages)
        argv = ["nb-dl", ITEM_ID, "1", "-o", str(target), "--log-file", str(root / "run.jsonl"), *args]
        with (
            patch.object(sys, "argv", argv),
            patch.object(core, "resolve_item", return_value=item) as resolve,
            patch.object(core, "download_page_image", return_value=False) as download_image,
            patch.object(core, "write_pdf", side_effect=lambda _paths, _pages, path, **kw: path.write_bytes(b"%PDF")),
            patch.object(core, "fetch_page_ocr", return_value=ocr) as fetch_ocr,
            redirect_stdout(io.StringIO()) as stdout,
            redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(cli.main(version="test"), 0)
        resolve.assert_called_once()
        return target, download_image, fetch_ocr, stdout.getvalue(), stderr.getvalue()

    def test_writes_same_selected_page_to_sidecar(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target, download_image, fetch_ocr, _, _ = self.run_export(root, "--with-ocr")
            self.assertEqual(target.read_bytes(), b"%PDF")
            download_image.assert_called_once()
            self.assertEqual(download_image.call_args.args[0].reader_page, 1)
            fetch_ocr.assert_called_once()
            sidecar = (root / "test-ocr.txt").read_text()
            self.assertIn("Reader page 1 ", sidecar)
            self.assertIn("Avissak", sidecar)
            self.assertNotIn("Reader page 2 ", sidecar)

    def test_keeps_pdf_when_ocr_is_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target, _, _, _, stderr = self.run_export(root, "--with-ocr", ocr=("", "no ALTO link"))
            self.assertTrue(target.is_file())
            self.assertFalse((root / "test-ocr.txt").exists())
            self.assertIn("no ALTO link", stderr)
            self.assertIn("PDF is available", stderr)

    def test_dry_run_does_not_fetch_images_or_ocr(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target, download_image, fetch_ocr, stdout, _ = self.run_export(root, "--with-ocr", "--dry-run")
            self.assertFalse(target.exists())
            self.assertIn(str(root / "test-ocr.txt"), stdout)
            download_image.assert_not_called()
            fetch_ocr.assert_not_called()

    def test_requires_pdf_output(self):
        with patch.object(sys, "argv", ["nb-dl", ITEM_ID, "--with-ocr", "--output-format", "cbz"]), redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as exc:
                cli.main(version="test")
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("--with-ocr requires PDF output", stderr.getvalue())

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from nb_dl import cli, core


ITEM_ID = "0000004ee44611385504a9d4f0639552"
READER_URL = f"https://www.nb.no/items/{ITEM_ID}"


class ReferenceTests(unittest.TestCase):
    def test_pasted_reader_url(self):
        reference = f" [Read](www.nb.no/items/{ITEM_ID.upper()}/?searchText=test&amp;page=0#anchor) "
        self.assertEqual(core.extract_item_id(reference), ITEM_ID)
        self.assertEqual(core.extract_query_page(reference), 0)

    def test_non_item_urls_do_not_take_ids_from_queries(self):
        for reference in [
            f"https://www.nb.no/search?searchText={ITEM_ID}",
            f"https://example.org/items/{ITEM_ID}",
            f"{READER_URL}0",
        ]:
            with self.subTest(reference=reference):
                self.assertIsNone(core.extract_item_id(reference))

    def test_id_and_api_links(self):
        for reference in [
            ITEM_ID.upper(),
            f"https://api.nb.no/catalog/v1/items/{ITEM_ID}?tracking=1",
            f"https://api.nb.no/catalog/v1/iiif/{ITEM_ID}/manifest",
        ]:
            with self.subTest(reference=reference):
                self.assertEqual(core.extract_item_id(reference), ITEM_ID)

    def test_encoded_urn_resolves(self):
        reference = "urn.nb.no/URN%3ANBN%3Ano-nb_digibok_2017032948178"
        urn = "URN:NBN:no-nb_digibok_2017032948178"
        manifest = "https://api.nb.no/catalog/v1/iiif/" + urn + "/manifest"
        item = {"metadata": {"identifiers": {"sesamId": ITEM_ID}}, "_links": {"presentation": {"href": manifest}}}
        with patch.object(core, "fetch_json", side_effect=[item, {}]) as fetch, patch.object(
            core, "extract_pages", return_value=[core.PageImage(1, "1", [], None, None, None)]
        ):
            self.assertEqual(core.resolve_item(reference, timeout=9, quality="highest").item_id, ITEM_ID)
        self.assertEqual(fetch.call_args_list[0].args, (core.ITEM_API_TEMPLATE.format(item_id=urn),))
        self.assertEqual(fetch.call_args_list[0].kwargs, {"timeout": 9, "retries": core.DEFAULT_RETRIES})

    def test_malformed_or_conflicting_page_param_is_not_the_whole_item(self):
        for query in ["page=", "page=-1", "page=two", "page=0&page=1"]:
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, "page parameter"):
                core.extract_query_page(f"{READER_URL}?{query}")

    def test_page_selector_uses_canvas_indices_and_overrides_bad_url_page(self):
        first = core.PageImage(1, "first", [], None, None, None)
        third = core.PageImage(3, "third", [], None, None, None)
        self.assertEqual(
            core.select_pages_for_request([first, third], f"{READER_URL}?page=bad", "2", 1, None, None),
            [third],
        )
        with self.assertRaisesRegex(ValueError, "no downloadable image"):
            core.select_reader_pages([first, third], [1])
        with self.assertRaisesRegex(ValueError, "out of range"):
            core.parse_reader_page_spec("0-999999999", max_page=2)

    def test_canonical_source_matches_downloaded_page(self):
        page = core.PageImage(3, "third", [], None, None, None)
        item = core.ResolvedItem(ITEM_ID, "Title", "", {}, [page])
        request = core.DownloadRequest(f"{READER_URL}?searchText=private&page=0", pages_spec="2")
        plan = core.DownloadPlan(request, item, [page], Path("out.pdf"))
        self.assertEqual(core.source_url_for_plan(plan), f"{READER_URL}?page=2")


class DownloadTests(unittest.TestCase):
    def test_cli_help_and_version_do_not_require_an_item(self):
        for option, expected in [("-h", "searchText"), ("--help", "Examples"), ("--version", "nb-dl 1.2.3")]:
            with self.subTest(option=option), patch.object(sys, "argv", ["nb-dl", option]), redirect_stdout(
                io.StringIO()
            ) as output, self.assertRaises(SystemExit) as exit_status:
                cli.main(version="1.2.3")
            self.assertEqual(exit_status.exception.code, 0)
            self.assertIn(expected, output.getvalue())

    def test_keep_images_preserves_the_reported_temporary_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page = core.PageImage(1, "first", [], None, None, None)
            item = core.ResolvedItem(ITEM_ID, "Title", "", {}, [page])
            target = root / "out.pdf"

            def save_page(_page, image, **_kwargs):
                image.write_bytes(b"fixture")
                return False

            for keep in [True, False]:
                request = core.DownloadRequest(
                    ITEM_ID, keep_images=keep, use_cache=False, downloads_dir=None, quality="fast",
                )
                plan = core.DownloadPlan(request, item, [page], target)
                with patch.object(core.tempfile, "tempdir", str(root)), patch.object(
                    core, "download_page_image", side_effect=save_page
                ), patch.object(core, "write_pdf"):
                    result = core.download_from_plan(plan)
                if keep:
                    self.assertIsNotNone(result.image_dir)
                    self.assertEqual(list(result.image_dir.glob("*.jpg"))[0].read_bytes(), b"fixture")
                else:
                    self.assertIsNone(result.image_dir)
                    self.assertEqual(len(list(root.glob("nb-dl-*"))), 1)

    def test_invalid_payload_and_404_try_another_candidate(self):
        candidates = [f"{READER_URL}/{name}.jpg" for name in ["bad", "missing", "good"]]
        # A synthetic JPEG with a start-of-frame and end marker.
        jpeg = bytes.fromhex("ffd8ffc0000b080001000101011100ffd9")
        responses = [io.BytesIO(b"<html>login</html>"), HTTPError(candidates[1], 404, "", {}, None), io.BytesIO(jpeg)]
        with tempfile.TemporaryDirectory() as directory, patch.object(core.urllib.request, "urlopen", side_effect=responses):
            target = Path(directory) / "page.jpg"
            page = core.PageImage(1, "1", candidates, None, None, None)
            self.assertFalse(core.download_page_image(page, target, 1, 0, False, None, None))
            self.assertEqual(target.read_bytes(), jpeg)
            self.assertEqual(list(Path(directory).iterdir()), [target])

    def test_cli_reports_local_and_network_failures(self):
        for error, message in [
            (PermissionError(13, "Permission denied", "/example/output.pdf"), "Local file error"),
            (URLError(TimeoutError("timed out")), "timed out"),
            (HTTPError(READER_URL, 404, "", {}, None), "404"),
        ]:
            with self.subTest(error=error), patch.object(sys, "argv", ["nb-dl", ITEM_ID]), patch.object(
                cli, "build_download_plan", side_effect=error
            ), redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(cli.main(), 6)
                self.assertIn(message, stderr.getvalue())

    def test_cookie_paste_accepts_header_and_hides_invalid_value(self):
        self.assertEqual(cli.normalize_cookie(" Cookie: session=example "), "session=example")
        with self.assertRaisesRegex(ValueError, "^Invalid cookie"):
            cli.normalize_cookie("session=example\nCookie: second=secret")

    def test_list_pages_ignores_pasted_page_number(self):
        page = core.PageImage(1, "first", [], None, None, None)
        item = core.ResolvedItem(ITEM_ID, "Title", "", {}, [page])
        with patch.object(sys, "argv", ["nb-dl", f"{READER_URL}?page=bad", "--list-pages"]), patch.object(
            cli, "resolve_item", return_value=item
        ), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(), 0)
        self.assertIn("0\t1\tfirst", output.getvalue())


class NBOcrTests(unittest.TestCase):
    alto_url = "https://api.nb.no:443/catalog/v1/metadata/item/altos/URN:NBN:no-page"
    alto = b"""<alto xmlns="http://www.loc.gov/standards/alto/ns-v3#"><Layout>
        <Page><PrintSpace><TextBlock>
          <TextLine><String CONTENT="Peer"/><SP/><String CONTENT="Gynt"/></TextLine>
          <TextLine><String CONTENT="Et"/><String CONTENT="digt"/></TextLine>
        </TextBlock></PrintSpace></Page></Layout></alto>"""

    def test_manifest_can_include_text_only_canvases(self):
        manifest = {"sequences": [{"canvases": [{
            "label": "first",
            "@seeAlso": [
                {"@id": "https://example.org/page.xml", "format": "application/alto+xml"},
                {"@id": self.alto_url, "format": "application/alto+xml"},
            ],
        }]}]}
        self.assertEqual(core.extract_pages(manifest, "highest"), [])
        page = core.extract_pages(manifest, "highest", include_text_only=True)[0]
        self.assertEqual(page.alto_url, self.alto_url)
        self.assertEqual(page.reader_page, 0)

    def test_ocr_exports_only_available_selected_pages_without_images(self):
        missing = core.PageImage(1, "first", [], None, None, None)
        available = core.PageImage(3, "third", [], None, None, None, alto_url=self.alto_url)
        item = core.ResolvedItem(ITEM_ID, "Title", "", {}, [missing, available])
        with tempfile.TemporaryDirectory() as directory, patch.object(
            core, "resolve_item", return_value=item
        ), patch.object(core.urllib.request, "urlopen", return_value=io.BytesIO(self.alto)) as fetch, patch.object(
            core, "download_page_image", side_effect=AssertionError("OCR must not download images")
        ):
            request = core.DownloadRequest(
                ITEM_ID, output_format="nb-ocr", pages_spec="0,2", working_directory=Path(directory),
                use_cache=False, downloads_dir=None,
            )
            plan = core.build_download_plan(request)
            result = core.download_from_plan(plan)
            self.assertEqual(plan.output_target.suffix, ".txt")
            self.assertEqual(result.downloaded_pages, 1)
            self.assertIn(0, result.unavailable_ocr_pages)
            self.assertIn("Peer Gynt\nEt digt", plan.output_target.read_text())
            self.assertNotIn("Reader page 0", plan.output_target.read_text())
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[0].full_url, self.alto_url)

    def test_no_available_text_preserves_existing_file(self):
        denied = core.PageImage(1, "first", [], None, None, None, alto_url=self.alto_url)
        item = core.ResolvedItem(ITEM_ID, "Title", "", {}, [denied])
        error = HTTPError(self.alto_url, 403, "", {}, io.BytesIO())
        with tempfile.TemporaryDirectory() as directory, patch.object(core.urllib.request, "urlopen", side_effect=error):
            target = Path(directory) / "existing.txt"
            target.write_text("previous")
            request = core.DownloadRequest(ITEM_ID, output_format="nb-ocr", downloads_dir=None)
            plan = core.DownloadPlan(request, item, [denied], target)
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                core.download_from_plan(plan)
            self.assertEqual(target.read_text(), "previous")
            self.assertEqual(list(Path(directory).iterdir()), [target])


class TextSearchTests(unittest.TestCase):
    def item(self):
        # Duplicate print labels must not affect matching or page order.
        first = core.PageImage(1, "1", [], None, None, None, page_id="URN:NBN:no-first")
        third = core.PageImage(3, "1", [], None, None, None, page_id="URN:NBN:no-third")
        return core.ResolvedItem(ITEM_ID, "Title", "", {}, [first, third])

    def test_url_text_selects_unique_manifest_pages(self):
        request = core.DownloadRequest(f"{READER_URL}?page=1&searchText=Fauske+%26+Salten")
        hits = [
            {"pageid": "URN:NBN:no-third"},
            {"pageid": "URN:NBN:no-first"},
            {"pageid": "URN:NBN:no-first"},
            {"pageid": "URN:NBN:no-unavailable"},
        ]
        with patch.object(core, "resolve_item", return_value=self.item()), patch.object(
            core, "fetch_json", return_value={"contentFragments": hits}
        ) as search, patch.object(core, "TEXT_FRAGMENT_LIMIT", 4):
            plan = core.build_download_plan(request, match_search_text=True)
        self.assertIn("/contentfragments?q=Fauske+%26+Salten&", search.call_args.args[0])
        self.assertEqual([page.reader_page for page in plan.selected_pages], [0, 2])
        self.assertIn("1 matching page", " ".join(plan.search_notes))
        self.assertIn("Additional matching pages may exist", " ".join(plan.search_notes))
        self.assertNotIn("searchText", core.source_url_for_plan(plan))

    def test_explicit_pages_ignore_search_text(self):
        request = core.DownloadRequest(f"{READER_URL}?searchText=ignored", pages_spec="2")
        with patch.object(core, "resolve_item", return_value=self.item()), patch.object(core, "fetch_json") as search:
            plan = core.build_download_plan(request, match_search_text=True)
        self.assertEqual([page.reader_page for page in plan.selected_pages], [2])
        search.assert_not_called()

    def test_no_hits_does_not_fall_back_to_url_page(self):
        request = core.DownloadRequest(f"{READER_URL}?page=0&searchText=missing")
        for response in [{"contentFragments": []}, {"_links": {"self": {"href": READER_URL}}}]:
            with self.subTest(response=response), patch.object(
                core, "resolve_item", return_value=self.item()
            ), patch.object(core, "fetch_json", return_value=response), self.assertRaisesRegex(ValueError, "no OCR matches"):
                core.build_download_plan(request, match_search_text=True)

    def test_manifest_records_page_id(self):
        manifest = {"sequences": [{"canvases": [{
            "@id": "https://api.nb.no/iiif/canvas/URN%3ANBN%3Ano-first",
            "images": [{"resource": {"@id": f"{READER_URL}/image.jpg"}}],
        }]}]}
        self.assertEqual(core.extract_pages(manifest, "highest")[0].page_id, "URN:NBN:no-first")


if __name__ == "__main__":
    unittest.main()

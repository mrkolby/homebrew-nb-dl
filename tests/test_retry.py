import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from nb_dl import core


URL = "https://api.nb.no/test"


class RetryTests(unittest.TestCase):
    def test_json_retries_rate_limit_and_network_failures(self):
        response = HTTPError(URL, 429, "rate limited", {"Retry-After": "7"}, io.BytesIO())
        with patch.object(core.urllib.request, "urlopen", side_effect=[
            response, URLError(TimeoutError()), io.BytesIO(b'{"ok": true}'),
        ]) as open_url, patch("time.sleep") as sleep:
            self.assertEqual(core.fetch_json(URL, timeout=1, retries=2), {"ok": True})
        self.assertEqual(open_url.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [7, 2])
        self.assertTrue(response.closed)

    def test_ocr_retries_transient_http_error_but_not_access_denied(self):
        busy = HTTPError(URL, 503, "busy", {}, io.BytesIO())
        denied = HTTPError(URL, 403, "denied", {}, io.BytesIO())
        with patch.object(core.urllib.request, "urlopen", side_effect=[busy, denied]) as open_url, patch(
            "time.sleep"
        ) as sleep:
            self.assertEqual(core.fetch_page_ocr(URL, timeout=1, retries=3), ("", "NB returned HTTP 403"))
        self.assertEqual(open_url.call_count, 2)
        sleep.assert_called_once_with(1)
        self.assertTrue(busy.closed)
        self.assertTrue(denied.closed)

    def test_image_retries_an_interrupted_body_without_leaving_staging_files(self):
        class InterruptedImage(io.BytesIO):
            def read(self, _size=-1):
                if not self.tell():
                    return super().read(1)
                raise TimeoutError("read timed out")

        jpeg = bytes.fromhex("ffd8ffc0000b080001000101011100ffd9")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "page.jpg"
            with patch.object(core.urllib.request, "urlopen", side_effect=[
                InterruptedImage(jpeg), io.BytesIO(jpeg),
            ]) as open_url, patch("time.sleep") as sleep:
                core.download_binary(URL, target, timeout=1, retries=1)
            self.assertEqual(target.read_bytes(), jpeg)
            self.assertEqual(list(Path(directory).iterdir()), [target])
        self.assertEqual(open_url.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_http_date_retry_after_applies_relative_to_utc_clock(self):
        instant = datetime(2026, 12, 7, tzinfo=timezone.utc)
        with patch.object(core, "datetime") as clock:
            clock.now.return_value = instant
            self.assertEqual(core.retry_after_delay(format_datetime(instant + timedelta(seconds=9), usegmt=True)), 9)
            self.assertEqual(core.retry_after_delay(format_datetime(instant - timedelta(seconds=9), usegmt=True)), 0)
        self.assertIsNone(core.retry_after_delay("malformed"))

    def test_large_retry_after_stops_instead_of_retrying_too_soon(self):
        failure = HTTPError(URL, 429, "rate limited", {"Retry-After": "600"}, io.BytesIO())
        with patch.object(core.urllib.request, "urlopen", side_effect=failure) as open_url, patch(
            "time.sleep"
        ) as sleep:
            with self.assertRaises(HTTPError):
                core.fetch_json(URL, timeout=1, retries=3)
        open_url.assert_called_once()
        sleep.assert_not_called()
        failure.close()

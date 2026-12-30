"""The Vision client is built when OCR first runs, not when the module is imported."""

import importlib
import os
import tempfile
import unittest
from unittest import mock

from backend.pipeline import ocr


class LazyClientTests(unittest.TestCase):
    def setUp(self):
        ocr._client = None
        self.addCleanup(setattr, ocr, "_client", None)

    def test_importing_needs_no_credentials(self):
        # Re-run the module's top level with a client that fails if it is ever built. Before the
        # change the client was created at import, so this would have raised.
        with mock.patch.object(ocr.vision, "ImageAnnotatorClient", side_effect=AssertionError("built at import")):
            importlib.reload(ocr)
        self.assertIsNone(ocr._client)

    def test_the_client_is_built_once_on_first_use(self):
        fake = mock.Mock()
        fake.text_detection.return_value = mock.Mock(text_annotations=[])
        with mock.patch.dict(os.environ, {"GOOGLE_CREDENTIALS": ""}), \
             mock.patch.object(ocr.vision, "ImageAnnotatorClient", return_value=fake) as build, \
             tempfile.NamedTemporaryFile(suffix=".png") as img:
            img.write(b"x"); img.flush()
            self.assertEqual(ocr.google_ocr(img.name), [])
            self.assertEqual(ocr.google_ocr(img.name), [])
        build.assert_called_once()

    def test_bad_credentials_json_falls_back_to_default_credentials(self):
        fake = mock.Mock()
        with mock.patch.dict(os.environ, {"GOOGLE_CREDENTIALS": "not json"}), \
             mock.patch.object(ocr.vision, "ImageAnnotatorClient", return_value=fake) as build:
            self.assertIs(ocr._get_client(), fake)
        build.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

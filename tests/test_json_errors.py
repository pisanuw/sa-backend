"""Errors Flask raises itself come back as JSON, like the API's own errors.

    .venv/bin/python -m unittest tests.test_json_errors -v
"""
import io
import os
import tempfile
import unittest

_tmp = tempfile.mkdtemp()
os.environ["AUTH_MODE"] = "dev"
os.environ["AUTO_CREATE_TABLES"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.sqlite"
os.environ.pop("K_SERVICE", None)

from backend.app_factory import create_app  # noqa: E402


class JsonErrorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.c = cls.app.test_client()

    def test_unknown_route_is_json_404(self):
        r = self.c.get("/no-such-route")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json(), {"error": "Not found"})

    def test_missing_job_is_json_404(self):
        r = self.c.get("/jobs/999999")
        self.assertEqual(r.status_code, 404)
        self.assertIn("error", r.get_json())

    def test_wrong_method_is_json_405(self):
        r = self.c.delete("/whoami")
        self.assertEqual(r.status_code, 405)
        self.assertEqual(r.get_json(), {"error": "Method not allowed"})

    def test_body_too_large_is_json_413(self):
        self.app.config["MAX_CONTENT_LENGTH"] = 10
        try:
            r = self.c.post("/jobs/process-upload", data={"file": (io.BytesIO(b"x" * 100), "a.png")},
                            content_type="multipart/form-data")
        finally:
            self.app.config["MAX_CONTENT_LENGTH"] = None
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.get_json(), {"error": "The upload is too large"})


if __name__ == "__main__":
    unittest.main()

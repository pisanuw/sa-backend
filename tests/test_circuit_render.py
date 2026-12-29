"""The optional TeX preview: what reaches the page when compiling fails, and what TeX can see.

No TeX engine is needed: subprocess.run is replaced, so these run anywhere.
    .venv/bin/python -m unittest tests.test_circuit_render -v
"""
import subprocess
import unittest
from unittest import mock

from backend.circuits import render


def _completed(returncode=1, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class RenderErrorTests(unittest.TestCase):
    def setUp(self):
        engine = mock.patch.object(render, "find_engine", return_value="pdflatex")
        engine.start()
        self.addCleanup(engine.stop)

    def test_a_failed_compile_keeps_the_tex_log_in_the_server_log(self):
        tex_log = "! LaTeX Error: File `secret.sty' not found.\nl.3 /home/app/.config/private"
        with mock.patch.object(render.subprocess, "run", return_value=_completed(1, tex_log)), \
                self.assertLogs("backend.circuits.render", level="WARNING") as logs:
            result = render.render_document("\\documentclass{standalone}")
        self.assertFalse(result.available)
        self.assertEqual(result.error, "The preview could not be compiled. The CircuiTikZ source is still available.")
        self.assertIn("secret.sty", "\n".join(logs.output))

    def test_a_timeout_says_so_in_plain_words(self):
        with mock.patch.object(render.subprocess, "run", side_effect=subprocess.TimeoutExpired("pdflatex", 90)):
            result = render.render_document("\\documentclass{standalone}")
        self.assertEqual(result.error, "The preview took too long to compile.")


SECRETS = {
    "ACCESSFLOW_OPENROUTER_API_KEY": "sk-or-test",
    "DATABASE_URL": "postgresql://user:pw@db/app",
    "SUPABASE_JWT_SECRET": "jwt-test",
}


class TexEnvironmentTests(unittest.TestCase):
    def setUp(self):
        engine = mock.patch.object(render, "find_engine", return_value="pdflatex")
        engine.start()
        self.addCleanup(engine.stop)
        env = mock.patch.dict(render.os.environ, {**SECRETS, "PATH": "/usr/bin:/bin", "HOME": "/home/app",
                                                  "TECTONIC_CACHE_DIR": "/opt/tectonic-cache"})
        env.start()
        self.addCleanup(env.stop)

    def compile_env(self):
        with mock.patch.object(render.subprocess, "run", return_value=_completed(1, "failed")) as run, \
                self.assertLogs("backend.circuits.render", level="WARNING"):
            render.render_document("\\documentclass{standalone}")
        return run.call_args.kwargs["env"]

    def test_tex_never_sees_api_keys_or_the_database(self):
        env = self.compile_env()
        for name in SECRETS:
            self.assertNotIn(name, env)
        self.assertEqual(env["PATH"], "/usr/bin:/bin")
        self.assertEqual(env["HOME"], "/home/app")
        self.assertEqual(env["TECTONIC_CACHE_DIR"], "/opt/tectonic-cache")

    def test_more_names_can_be_passed_on_purpose(self):
        with mock.patch.dict(render.os.environ, {"TEX_ENV_PASSTHROUGH": "HTTPS_PROXY", "HTTPS_PROXY": "http://proxy:3128"}):
            env = self.compile_env()
        self.assertEqual(env["HTTPS_PROXY"], "http://proxy:3128")
        self.assertNotIn("ACCESSFLOW_OPENROUTER_API_KEY", env)

    def test_the_pdf_renderer_child_sees_only_path_and_pythonpath(self):
        from backend.circuits import pdf_render
        from backend.circuits.slides import DeckError

        failed = _completed(pdf_render.KNOWN_ERROR_EXIT, b'{"error": "The PDF could not be read."}', b"")
        with mock.patch.object(pdf_render.subprocess, "run", return_value=failed) as run, \
                self.assertRaises(DeckError):
            pdf_render.render_pdf(b"%PDF-1.4 not really")
        self.assertEqual(set(run.call_args.kwargs["env"]), {"PATH", "PYTHONPATH"})


if __name__ == "__main__":
    unittest.main()

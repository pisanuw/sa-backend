"""The LLM wrapper talks to OpenRouter only, and ignores any Gemini key in the environment."""

import os
import unittest
from unittest import mock

from backend import llm

KEYS = ("ACCESSFLOW_OPENROUTER_API_KEY", "GEMINI_API_KEY")


class OpenRouterOnlyTests(unittest.TestCase):
    def env(self, **keys):
        """Run with exactly these keys set (any in a local .env are removed for the test)."""
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for k in KEYS:
            os.environ.pop(k, None)
        os.environ.update(keys)
        llm._client = None  # the client is cached per process
        self.addCleanup(setattr, llm, "_client", None)

    def test_with_a_key_the_client_uses_openrouter(self):
        self.env(ACCESSFLOW_OPENROUTER_API_KEY="or-key")
        self.assertTrue(llm.is_configured())
        self.assertIn("openrouter.ai", str(llm.get_client().base_url))

    def test_no_key_means_not_configured(self):
        self.env()
        self.assertFalse(llm.is_configured())
        with self.assertRaises(RuntimeError):
            llm.get_client()

    def test_a_gemini_key_alone_is_ignored(self):
        self.env(GEMINI_API_KEY="g-key")
        self.assertFalse(llm.is_configured())
        with self.assertRaises(RuntimeError):
            llm.get_client()

    def test_a_gemini_key_never_takes_over(self):
        self.env(GEMINI_API_KEY="g-key", ACCESSFLOW_OPENROUTER_API_KEY="or-key")
        self.assertIn("openrouter.ai", str(llm.get_client().base_url))

    def test_quotes_and_spaces_around_the_key_are_dropped(self):
        self.env(ACCESSFLOW_OPENROUTER_API_KEY=' "or-key" ')
        self.assertTrue(llm.is_configured())
        self.assertEqual(llm.get_client().api_key, "or-key")

    def test_the_model_name_is_sent_unchanged(self):
        self.env(ACCESSFLOW_OPENROUTER_API_KEY="or-key")
        reply = mock.Mock()
        reply.choices = [mock.Mock(message=mock.Mock(content=" hi "))]
        client = mock.Mock()
        client.chat.completions.create.return_value = reply
        with mock.patch.object(llm, "get_client", return_value=client):
            self.assertEqual(llm.complete("hello", model="google/gemini-x", retries=1), "hi")
        self.assertEqual(client.chat.completions.create.call_args.kwargs["model"], "google/gemini-x")

    def test_the_options_page_agrees_with_the_client_about_a_junk_key(self):
        from backend.pipeline import chart_extract

        for key, expected in (('  ""  ', False), (" 'or-key' ", True)):
            self.env(ACCESSFLOW_OPENROUTER_API_KEY=key)
            self.assertEqual(chart_extract.extraction_options()["llm"], expected)
            self.assertEqual(llm.is_configured(), expected)


if __name__ == "__main__":
    unittest.main()

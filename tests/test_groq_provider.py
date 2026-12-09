import unittest

from config import config
from core import ai


class GroqProviderTests(unittest.TestCase):
    def setUp(self):
        self.original = {
            "groq_api_key": config.groq_api_key,
            "groq_base_url": config.groq_base_url,
            "groq_model": config.groq_model,
        }
        object.__setattr__(config, "groq_api_key", "gsk_test_placeholder")
        object.__setattr__(config, "groq_base_url", "https://api.groq.com/openai/v1")
        object.__setattr__(config, "groq_model", "openai/gpt-oss-20b")

    def tearDown(self):
        for key, value in self.original.items():
            object.__setattr__(config, key, value)

    def test_groq_provider_configuration(self):
        self.assertTrue(ai.is_provider_configured("groq"))
        self.assertEqual(
            ai._provider_config("groq"),
            ("gsk_test_placeholder", "https://api.groq.com/openai/v1"),
        )

    def test_piko_compatible_completion_token_parameter(self):
        self.assertEqual(
            ai._completion_token_args("groq", 2048),
            {"max_completion_tokens": 2048},
        )
        self.assertEqual(
            ai._completion_token_args("xai", 2048),
            {"max_tokens": 2048},
        )

    def test_groq_key_is_redacted_from_errors(self):
        detail = ai._safe_error_detail("Authorization failed: gsk_test_placeholder")
        self.assertNotIn("gsk_test_placeholder", detail)
        self.assertIn("[redacted]", detail)


if __name__ == "__main__":
    unittest.main()

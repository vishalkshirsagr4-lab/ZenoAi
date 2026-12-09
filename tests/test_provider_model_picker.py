import unittest
from unittest.mock import Mock, patch

from config import config
from routes import webhook


class ProviderModelPickerTests(unittest.TestCase):
    def setUp(self):
        self.original = {
            "apinex_api_key": config.apinex_api_key,
            "apinex_base_url": config.apinex_base_url,
        }
        object.__setattr__(config, "apinex_api_key", "apinex-test-key")
        object.__setattr__(config, "apinex_base_url", "https://api.apinex.bond/v1")

    def tearDown(self):
        for key, value in self.original.items():
            object.__setattr__(config, key, value)

    @patch.object(webhook.HTTP, "get")
    def test_fetches_only_unique_free_models_from_live_catalog(self, get):
        response = Mock()
        response.json.return_value = {
            "data": [
                {"id": "free/gemini-4-hydrogen", "name": "Gemini 4 Hydrogen"},
                {"id": "claude-sonnet-5.5", "name": "Claude Sonnet"},
                {"id": "free/deepseek-v4-flash", "name": "DeepSeek V4 Flash"},
                {"id": "free/gemini-4-hydrogen", "name": "Duplicate"},
                {"id": "free/invalid model"},
                {"id": "free/" + ("x" * 130)},
            ]
        }
        get.return_value = response

        models = webhook._fetch_apinex_free_models()

        self.assertEqual(
            [item["id"] for item in models],
            ["free/deepseek-v4-flash", "free/gemini-4-hydrogen"],
        )
        get.assert_called_once_with(
            "https://api.apinex.bond/v1/models",
            headers={"Authorization": "Bearer apinex-test-key"},
            timeout=25,
        )
        response.raise_for_status.assert_called_once()

    def test_provider_picker_marks_active_provider(self):
        with patch.object(webhook, "get_current_provider", return_value="groq"), \\
             patch.object(webhook, "is_provider_configured", return_value=True):
            keyboard = webhook._provider_picker_keyboard()

        buttons = [button for row in keyboard["inline_keyboard"] for button in row]
        active = [button["text"] for button in buttons if "ACTIVE" in button["text"]]
        self.assertEqual(len(active), 1)
        self.assertIn("Groq / Piko", active[0])
        self.assertTrue(any(button["callback_data"] == "own_models" for button in buttons))

    @patch.object(webhook, "send_text")
    @patch.object(webhook, "_fetch_apinex_free_models")
    @patch.object(webhook, "get_model_for_provider", return_value="free/deepseek-v4-flash")
    @patch.object(webhook, "get_current_provider", return_value="groq")
    def test_model_picker_pages_and_marks_selected_apinex_model(
        self, current_provider, current_model, fetch_models, send
    ):
        fetch_models.return_value = [
            {"id": f"free/model-{index}", "name": f"Model {index}"}
            for index in range(10)
        ]

        webhook._send_apinex_model_picker(123, page=1)

        args = send.call_args.args
        self.assertEqual(args[0], 123)
        self.assertIn("Page: <b>2/2</b>", args[1])
        keyboard = args[2]["inline_keyboard"]
        callbacks = [button["callback_data"] for row in keyboard for button in row]
        self.assertIn("own_model_select_8", callbacks)
        self.assertIn("own_model_select_9", callbacks)
        self.assertIn("own_model_page_0", callbacks)
        self.assertIn("Selecting a model will activate APInex automatically.", args[1])


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch

from routes import webhook


class MenuNavigationTests(unittest.TestCase):
    def setUp(self):
        self.callback = {
            "message": {
                "message_id": 321,
                "chat": {"id": 12345},
            }
        }

    @patch.object(webhook, "_api", return_value=True)
    def test_callback_screen_edits_existing_message(self, api):
        result = webhook._replace_callback_message(
            self.callback,
            "<b>Settings</b>",
            {"inline_keyboard": [[{"text": "Home", "callback_data": "home"}]]},
            "HTML",
        )

        self.assertTrue(result)
        api.assert_called_once()
        method, payload = api.call_args.args
        self.assertEqual(method, "editMessageText")
        self.assertEqual(payload["chat_id"], 12345)
        self.assertEqual(payload["message_id"], 321)
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertIn("reply_markup", payload)

    @patch.object(webhook, "send_text", return_value={"message_id": 999})
    @patch.object(webhook, "_api", side_effect=[
        RuntimeError("Bad Request: message can't be edited"),
        True,
    ])
    def test_uneditable_callback_screen_is_deleted_then_replaced(self, api, send):
        result = webhook._replace_callback_message(
            self.callback,
            "New screen",
            {"inline_keyboard": []},
        )

        self.assertEqual(result, {"message_id": 999})
        self.assertEqual(api.call_args_list[0].args[0], "editMessageText")
        self.assertEqual(api.call_args_list[1].args[0], "deleteMessage")
        send.assert_called_once_with(
            12345, "New screen", {"inline_keyboard": []}, None
        )

    @patch.object(webhook, "_api", side_effect=RuntimeError("Bad Request: message is not modified"))
    def test_unchanged_screen_is_not_duplicated(self, api):
        result = webhook._replace_callback_message(self.callback, "Same screen")
        self.assertEqual(result, 321)
        api.assert_called_once()


if __name__ == "__main__":
    unittest.main()

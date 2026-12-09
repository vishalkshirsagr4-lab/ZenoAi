import unittest
from unittest.mock import patch

from routes import webhook


class GroupAssistantTests(unittest.TestCase):
    def test_group_live_preview_keeps_text_and_code_formatting(self):
        preview = webhook._markdown_preview_html(
            "## Notes App\\nUse **bold** text and `localStorage`.\\n"
            "```python\\nprint('<notes>')\\n"
            "```"
        )
        self.assertIn("<b>Notes App</b>", preview)
        self.assertIn("<b>bold</b>", preview)
        self.assertIn("<code>localStorage</code>", preview)
        self.assertIn('<pre><code class="language-python">', preview)
        self.assertIn("print(&#x27;&lt;notes&gt;&#x27;)", preview)

    @patch.object(webhook, "_api", return_value=True)
    @patch.object(webhook, "send_text", return_value={"message_id": 777})
    @patch.object(webhook.time, "monotonic", return_value=2.0)
    def test_group_streamer_edits_preview_and_removes_it(self, monotonic, send, api):
        streamer = webhook._make_group_live_streamer(-100123)
        send.assert_called_once()
        streamer("A" * 100)
        self.assertEqual(api.call_args.args[0], "editMessageText")
        self.assertEqual(api.call_args.args[1]["message_id"], 777)
        streamer.cleanup()
        self.assertEqual(api.call_args.args[0], "deleteMessage")
        self.assertEqual(api.call_args.args[1]["message_id"], 777)

    def test_group_session_is_stable_and_isolated(self):
        first = webhook._group_session_id(-100123, 456)
        self.assertEqual(first, webhook._group_session_id(-100123, 456))
        self.assertNotEqual(first, webhook._group_session_id(-100123, 789))
        self.assertNotEqual(first, webhook._group_session_id(-100999, 456))
        self.assertLess(first, 0)

    @patch.object(webhook, "_bot_username", return_value="zeno_test_bot")
    def test_mention_triggers_group_reply(self, username):
        message = {"text": "@zeno_test_bot please explain this Python error"}
        self.assertTrue(webhook._is_group_trigger(message))
        self.assertEqual(
            webhook._strip_group_mention(message["text"]),
            "please explain this Python error",
        )

    @patch.object(webhook, "_bot_username", return_value="zeno_test_bot")
    def test_unrelated_group_chatter_does_not_trigger(self, username):
        message = {"text": "Can someone help me with Python?"}
        self.assertFalse(webhook._is_group_trigger(message))

    @patch.object(webhook, "_bot_username", return_value="zeno_test_bot")
    def test_reply_to_zeno_message_triggers(self, username):
        message = {
            "text": "Can you show another example?",
            "reply_to_message": {
                "from": {"is_bot": True, "username": "zeno_test_bot"}
            },
        }
        self.assertTrue(webhook._is_group_trigger(message))

    @patch.object(webhook, "_bot_username", return_value="zeno_test_bot")
    def test_reply_to_other_bot_does_not_trigger(self, username):
        message = {
            "text": "Explain this",
            "reply_to_message": {
                "from": {"is_bot": True, "username": "another_bot"}
            },
        }
        self.assertFalse(webhook._is_group_trigger(message))


if __name__ == "__main__":
    unittest.main()

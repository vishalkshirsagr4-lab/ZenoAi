import unittest
from unittest.mock import patch

from routes import webhook


class GroupAssistantTests(unittest.TestCase):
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

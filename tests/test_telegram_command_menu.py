import unittest
from unittest.mock import patch
from core import telegram_commands
from types import SimpleNamespace

class TelegramCommandMenuTests(unittest.TestCase):
    @patch.object(telegram_commands, "_set_commands")
    @patch.object(telegram_commands, "list_admins", return_value=[{"user_id": 222}])
    def test_registers_user_and_scoped_admin_menus(self, admins, set_commands):
        with patch.object(telegram_commands, "config", SimpleNamespace(owner_id=111, bot_token="test")):
            count = telegram_commands.register_command_menus()
        self.assertEqual(count, 2)
        self.assertEqual(set_commands.call_count, 4)
        user_commands, user_scope = set_commands.call_args_list[0].args
        self.assertEqual(user_scope, {"type": "all_private_chats"})
        self.assertIn("start", [item["command"] for item in user_commands])
        self.assertEqual(set_commands.call_args_list[1].args[1], {"type": "all_group_chats"})
        scoped = {call.args[1]["user_id"]: call.args[0] for call in set_commands.call_args_list[2:]}
        self.assertIn("stats", [item["command"] for item in scoped[222]])
        self.assertIn("provider", [item["command"] for item in scoped[111]])
        self.assertNotIn("provider", [item["command"] for item in scoped[222]])

    def test_owner_menu_contains_owner_commands(self):
        commands = {item["command"] for item in telegram_commands.OWNER_COMMANDS}
        self.assertTrue({"provider", "model", "addadmin", "removeadmin", "audit"}.issubset(commands))

if __name__ == "__main__":
    unittest.main()

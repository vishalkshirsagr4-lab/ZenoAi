"""Register Telegram's native slash-command suggestions for users and admins."""
import json
import logging
import requests
from config import config
from core.storage import list_admins

log = logging.getLogger("zeno.commands")
API = f"https://api.telegram.org/bot{config.bot_token}"

USER_COMMANDS = [
    {"command": "start", "description": "Open the ZenoAI dashboard"},
    {"command": "help", "description": "Show help and usage"},
    {"command": "clear", "description": "Clear conversation context"},
    {"command": "membership", "description": "View your plan and usage"},
    {"command": "about", "description": "About ZenoAI"},
    {"command": "subscribe", "description": "Get bot announcements"},
    {"command": "unsubscribe", "description": "Stop bot announcements"},
]
ADMIN_COMMANDS = USER_COMMANDS + [
    {"command": "admin", "description": "Open the admin control panel"},
    {"command": "stats", "description": "View bot and membership statistics"},
    {"command": "ban", "description": "Ban a user: /ban USER_ID"},
    {"command": "unban", "description": "Unban a user: /unban USER_ID"},
    {"command": "broadcast", "description": "Send an announcement to subscribers"},
]
GROUP_COMMANDS = [
    {"command": "grouphelp", "description": "How to use ZenoAI in this group"},
    {"command": "groupstatus", "description": "View this group AI status"},
    {"command": "groupmode", "description": "Group admins: enable or pause AI"},
    {"command": "groupclear", "description": "Clear your own group conversation memory"},
]
OWNER_COMMANDS = ADMIN_COMMANDS + [
    {"command": "addadmin", "description": "Add an admin: /addadmin USER_ID"},
    {"command": "removeadmin", "description": "Remove an admin: /removeadmin USER_ID"},
    {"command": "provider", "description": "Choose or switch AI provider"},
    {"command": "model", "description": "Choose an APInex free model"},
    {"command": "testai", "description": "Test the active AI provider"},
    {"command": "tokens", "description": "Set response token limit"},
    {"command": "prompt", "description": "Update AI behavior instructions"},
    {"command": "maintenance", "description": "Toggle maintenance mode"},
    {"command": "grant", "description": "Grant membership: /grant USER_ID DAYS"},
    {"command": "revoke", "description": "Revoke membership: /revoke USER_ID"},
    {"command": "forceadd", "description": "Add a required channel"},
    {"command": "forceremove", "description": "Remove a required channel"},
    {"command": "forcelist", "description": "List required channels"},
    {"command": "limits", "description": "Set trial and free-plan limits"},
    {"command": "audit", "description": "View recent admin actions"},
]

def _set_commands(commands, scope):
    response = requests.post(
        f"{API}/setMyCommands",
        data={"commands": json.dumps(commands, ensure_ascii=False), "scope": json.dumps(scope)},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", "Telegram setMyCommands failed"))
    return True

def register_command_menus():
    """Set normal user suggestions globally and elevated menus per admin."""
    _set_commands(USER_COMMANDS, {"type": "all_private_chats"})
    _set_commands(GROUP_COMMANDS, {"type": "all_group_chats"})
    admin_ids = {int(row["user_id"]) for row in list_admins()}
    if config.owner_id:
        admin_ids.add(int(config.owner_id))
    registered = 0
    for user_id in sorted(admin_ids):
        commands = OWNER_COMMANDS if user_id == int(config.owner_id) else ADMIN_COMMANDS
        scope = {"type": "chat_member", "chat_id": user_id, "user_id": user_id}
        try:
            _set_commands(commands, scope)
            registered += 1
        except Exception:
            log.warning("Could not register command suggestions for admin %s", user_id, exc_info=True)
    log.info("Telegram command suggestions registered for users and %s admins", registered)
    return registered

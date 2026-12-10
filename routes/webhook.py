import html
import io
import json
import logging
import re
import time
import zipfile
import requests
from config import config
from core.ai import AIProviderError, ask_ai, test_ai, get_current_provider, get_model_for_provider, is_provider_configured
from core.project_reader import read_zip_bytes, read_tar_bytes, read_single_source
from core.project_builder import build_project, is_project_build_request
from core.storage import (
    clear_history, register_user, is_banned, is_admin, add_admin, remove_admin,
    set_banned, stats, list_admins, set_setting, get_setting, subscribers,
    set_subscription, recent_audit, get_membership, consume_ai_request,
    grant_membership, revoke_membership, membership_stats, register_group,
    get_group, set_group_enabled,
)

log = logging.getLogger("zeno.telegram")
API = f"https://api.telegram.org/bot{config.bot_token}"
FILE_API = f"https://api.telegram.org/file/bot{config.bot_token}"
HTTP = requests.Session()
HTTP.headers.update({"User-Agent": "ZenoAI-Telegram/1.0"})
MAX_MESSAGE = 3900
_BOT_USERNAME = None
RICH_MESSAGE_LIMIT = 30000


def _api(method, data=None, files=None, timeout=60):
    response = HTTP.post(f"{API}/{method}", data=data, files=files, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", f"Telegram {method} failed"))
    return payload.get("result")


def send_text(chat_id, text, reply_markup=None, parse_mode=None):
    payload = {"chat_id": chat_id, "text": str(text)[:4096], "disable_web_page_preview": True}
    if reply_markup:
        import json
        payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    if parse_mode:
        payload["parse_mode"] = parse_mode
    return _api("sendMessage", payload)


def _replace_callback_message(callback, text, reply_markup=None, parse_mode=None):
    """Replace the tapped menu screen instead of stacking a new message."""
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    if not chat_id or not message_id:
        return send_text(chat_id, text, reply_markup, parse_mode)
    payload = {
        "chat_id": chat_id, "message_id": message_id,
        "text": str(text)[:4096], "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    if parse_mode:
        payload["parse_mode"] = parse_mode
    try:
        return _api("editMessageText", payload)
    except Exception as exc:
        if "message is not modified" in str(exc).lower():
            return message_id
        log.debug("Menu edit failed; replacing old message", exc_info=True)
        try:
            _api("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
        except Exception:
            log.debug("Could not delete previous menu", exc_info=True)
        return send_text(chat_id, text, reply_markup, parse_mode)


def _provider_picker_keyboard():
    active = get_current_provider()
    labels = {"apinex": "🟣 APInex", "xai": "🚀 xAI / Grok", "groq": "🟢 Groq / Piko"}
    styles = {"apinex": "primary", "xai": "success", "groq": "success"}
    rows = []
    for provider in ("apinex", "xai", "groq"):
        configured = is_provider_configured(provider)
        suffix = " ✓ ACTIVE" if provider == active else ""
        suffix += "" if configured else " · key missing"
        rows.append([{
            "text": labels[provider] + suffix,
            "callback_data": "own_provider_" + provider,
            "style": styles[provider],
        }])
    rows.append([{"text": "🧠 Choose APInex model", "callback_data": "own_models", "style": "primary"}])
    rows.append([{"text": "⬅️ AI settings", "callback_data": "own_ai"}])
    return {"inline_keyboard": rows}


def _fetch_apinex_free_models():
    """Return the live free chat-model catalog exposed by APInex."""
    if not config.apinex_api_key:
        raise RuntimeError("APInex is not configured. Add APINEX_API_KEY in Render.")
    response = HTTP.get(
        config.apinex_base_url.rstrip("/") + "/models",
        headers={"Authorization": "Bearer " + config.apinex_api_key},
        timeout=25,
    )
    response.raise_for_status()
    payload = response.json()
    entries = payload if isinstance(payload, list) else payload.get("data", payload.get("models", []))
    if not isinstance(entries, list):
        raise ValueError("APInex returned an unexpected model-list format.")
    models = []
    seen = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or item.get("model") or "").strip()
        if not model_id.startswith("free/") or len(model_id) > 120 or any(ch.isspace() for ch in model_id):
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        display = str(item.get("name") or item.get("display_name") or model_id).strip()
        models.append({"id": model_id, "name": display[:48] or model_id})
    models.sort(key=lambda item: item["name"].lower())
    return models


def _send_apinex_model_picker(chat_id, page=0, callback=None):
    models = _fetch_apinex_free_models()
    if not models:
        message = "⚠️ APInex did not return any free/ chat models for this API key."
        if callback:
            _replace_callback_message(callback, message, home_keyboard())
        else:
            send_text(chat_id, message, home_keyboard())
        return
    page_size = 8
    page_count = (len(models) + page_size - 1) // page_size
    page = max(0, min(int(page), page_count - 1))
    start = page * page_size
    current = get_model_for_provider("apinex")
    rows = []
    for offset in range(start, min(start + page_size, len(models)), 2):
        row = []
        for index in range(offset, min(offset + 2, len(models))):
            item = models[index]
            active = " ✓" if item["id"] == current else ""
            label = item["name"][:30] + active
            callback_data = "own_model_select_" + str(index)
            row.append({"text": label, "callback_data": callback_data, "style": "success" if active else "primary"})
        rows.append(row)
    navigation = []
    if page > 0:
        navigation.append({"text": "⬅️ Previous", "callback_data": "own_model_page_" + str(page - 1)})
    if page + 1 < page_count:
        navigation.append({"text": "Next ➡️", "callback_data": "own_model_page_" + str(page + 1)})
    if navigation:
        rows.append(navigation)
    rows.append([{"text": "🔄 Refresh models", "callback_data": "own_model_page_" + str(page)}])
    rows.append([{"text": "⬅️ Provider settings", "callback_data": "own_ai"}])
    active_provider = get_current_provider()
    note = (
        "Selecting a model will activate APInex automatically."
        if active_provider != "apinex"
        else "Tap a model below to activate it."
    )
    screen_text = (
        "🧠 <b>APInex free model library</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📚 Available free models: <b>{len(models)}</b>\n"
        f"📄 Page: <b>{page + 1}/{page_count}</b>\n\n"
        + note
        + "\n\n<code>free/...</code> models are loaded live from your APInex account."
    )
    if callback:
        _replace_callback_message(callback, screen_text, {"inline_keyboard": rows}, "HTML")
    else:
        send_text(chat_id, screen_text, {"inline_keyboard": rows}, "HTML")


CODE_LANGUAGES = {
    "python": ".py", "py": ".py", "javascript": ".js", "js": ".js",
    "typescript": ".ts", "ts": ".ts", "jsx": ".jsx", "tsx": ".tsx",
    "java": ".java", "kotlin": ".kt", "dart": ".dart", "c": ".c",
    "cpp": ".cpp", "c++": ".cpp", "csharp": ".cs", "cs": ".cs",
    "go": ".go", "rust": ".rs", "rs": ".rs", "php": ".php",
    "ruby": ".rb", "rb": ".rb", "swift": ".swift", "sql": ".sql",
    "html": ".html", "css": ".css", "json": ".json", "yaml": ".yaml",
    "yml": ".yml", "bash": ".sh", "sh": ".sh", "shell": ".sh",
    "powershell": ".ps1", "ps1": ".ps1", "xml": ".xml", "toml": ".toml",
    "markdown": ".md", "md": ".md",
}
CODE_REQUEST_RE = re.compile(
    r"\b(write|create|generate|build|implement|code|program|script|develop)\b",
    re.IGNORECASE,
)
PROJECT_REQUEST_RE = re.compile(
    r"\b(project|application|app|website|web\s*app|dashboard|telegram\s+bot|discord\s+bot|"
    r"api|backend|frontend|full[- ]stack|mobile\s+app|desktop\s+app)\b",
    re.IGNORECASE,
)
FILE_HINT_RE = re.compile(
    r"^\s*(?:#|//|/\*|<!--|;|--)?\s*(?:file|filename|path)\s*:\s*([^\s*]+)",
    re.IGNORECASE,
)


def _code_blocks(answer):
    fence = chr(96) * 3
    pattern = re.compile(r"(?s)" + re.escape(fence) + r"([A-Za-z0-9_+#.-]*)(?:[ \t]+([^\n]+))?\n(.*?)" + re.escape(fence))
    blocks = []
    for match in pattern.finditer(answer):
        language = (match.group(1) or "").strip().lower()
        hint = (match.group(2) or "").strip()
        body = match.group(3).strip("\n\r")
        filename = None
        if hint:
            candidate = hint.split()[0].strip(chr(96) + "'\"")
            if candidate.lower().startswith(("filename=", "file=")):
                candidate = candidate.split("=", 1)[1]
            if "/" in candidate or "." in candidate:
                filename = candidate
        lines = body.splitlines()
        if lines:
            file_match = FILE_HINT_RE.match(lines[0])
            if file_match:
                filename = file_match.group(1).strip(chr(96) + "'\"")
                body = "\n".join(lines[1:]).lstrip("\n")
        blocks.append({"language": language, "filename": filename, "content": body})
    return blocks


DIRECT_CODE_MAX_CHARS = 9000
DIRECT_CODE_MAX_FILES = 3
ZIP_REQUEST_RE = re.compile(
    r"\b(zip|zip\s+file|archive|bundle|downloadable|package\s+(?:it|the\s+project))\b",
    re.IGNORECASE,
)


def _safe_output_path(name):
    """Keep useful project folders while rejecting absolute/traversal paths."""
    raw = str(name or "").replace("\\", "/").strip().strip(chr(96) + "'\"")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw) or "\x00" in raw:
        return None
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", part) for part in parts):
        return None
    if "." not in parts[-1] and parts[-1].lower() not in {
        "dockerfile", "makefile", "procfile", "justfile", "license"
    }:
        return None
    return "/".join(parts)


def _unique_output_path(path, used):
    if path not in used:
        used.add(path)
        return path
    folder, _, filename = path.rpartition("/")
    stem, dot, suffix = filename.rpartition(".")
    if not dot:
        stem, suffix = filename, "txt"
    index = 2
    while True:
        candidate_name = f"{stem}_{index}.{suffix}"
        candidate = f"{folder}/{candidate_name}" if folder else candidate_name
        if candidate not in used:
            used.add(candidate)
            return candidate
        index += 1


def _should_package_code(blocks, answer, user_prompt):
    if ZIP_REQUEST_RE.search(user_prompt or ""):
        return True
    # Multi-file apps/projects need their folder structure preserved even when
    # the source is short; sending those files as separate chat messages is awkward.
    if PROJECT_REQUEST_RE.search(user_prompt or "") and len(blocks) > 1:
        return True
    total_chars = sum(len(block.get("content", "")) for block in blocks)
    return total_chars > DIRECT_CODE_MAX_CHARS or len(blocks) > DIRECT_CODE_MAX_FILES


def _project_tree_paths(answer):
    """Read explicit file paths from the PROJECT STRUCTURE section."""
    fence = chr(96) * 3
    before_code = str(answer or "").split(fence, 1)[0]
    lines = before_code.splitlines()
    in_tree = False
    paths = []
    allowed_special = {"dockerfile", "makefile", "procfile", "requirements.txt", "readme.md", ".gitignore"}
    for line in lines:
        stripped = line.strip()
        if re.search(r"project\s+(?:structure|tree|files)", stripped, re.IGNORECASE):
            in_tree = True
            continue
        if not in_tree:
            continue
        if not stripped:
            if paths:
                break
            continue
        candidate = re.sub(r"^[\s|+\-]*", "", stripped)
        candidate = re.sub(r"^[├└│─]+", "", candidate).strip()
        candidate = candidate.split("  ", 1)[0].strip().strip(chr(96))
        candidate = candidate.rstrip("/")
        if not candidate:
            continue
        base = candidate.rsplit("/", 1)[-1].lower()
        if "." not in base and base not in allowed_special:
            continue
        safe = _safe_output_path(candidate)
        if safe and safe not in paths:
            paths.append(safe)
    return paths


def _project_readme(files, answer):
    names = "\n".join(f"- {name}" for name, _ in files)
    fence = chr(96) * 3
    notes = re.sub(r"(?s)" + fence + r".*?" + fence, "", str(answer or "")).strip()
    notes = notes[:3500] if notes else "No additional setup notes were provided."
    return (
        "# ZenoAI generated project\n\n"
        "This archive contains source files generated for your request. Review the files before running them.\n\n"
        "## Included files\n" + names + "\n\n"
        "## Setup instructions\n"
        "1. Extract this ZIP into a new folder.\n"
        "2. Open the folder and check its dependency/configuration files (for example, requirements.txt, pyproject.toml, or package.json).\n"
        "3. Install dependencies using the package manager for the project. For Python, a typical command is python -m pip install -r requirements.txt; for Node.js, use npm install when package.json is present.\n"
        "4. If .env.example is included, copy it to .env and fill in your own values. Never share or commit real API keys/passwords.\n"
        "5. Read the generation notes below for the intended entry point and run command. The exact command depends on the files included.\n\n"
        "## Generation notes\n" + notes + "\n"
    )


def _build_code_artifact(answer, user_prompt):
    if not (CODE_REQUEST_RE.search(user_prompt or "") or ZIP_REQUEST_RE.search(user_prompt or "")):
        return None
    blocks = _code_blocks(answer)
    if not blocks or not _should_package_code(blocks, answer, user_prompt):
        return None

    used = set()
    files = []
    tree_paths = _project_tree_paths(answer)
    for index, block in enumerate(blocks, 1):
        filename = _safe_output_path(block.get("filename"))
        if not filename and index <= len(tree_paths):
            filename = tree_paths[index - 1]
        if not filename and len(blocks) == 1:
            extension = CODE_LANGUAGES.get(block.get("language", "").split("-", 1)[0], ".txt")
            filename = "main" + extension
        if not filename:
            # Do not silently manufacture file_01.py-style names for a project.
            # Such archives are worse than a visible, copyable model response.
            log.warning("Project code block %s has no reliable filename; refusing malformed ZIP", index)
            return None
        filename = _unique_output_path(filename, used)
        files.append((filename, block.get("content", "")))

    if not any(name.lower().endswith("readme.md") for name, _ in files):
        files.append(("README.md", _project_readme(files, answer)))

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for filename, content in files:
            bundle.writestr(filename, content)
    archive.seek(0)
    archive.name = "zenoai_project.zip"
    return ("zip", archive, len(files))

def _send_document(chat_id, file_obj, filename, caption, mime_type="application/octet-stream"):
    file_obj.seek(0)
    return _api(
        "sendDocument",
        {"chat_id": chat_id, "caption": caption},
        files={"document": (filename, file_obj, mime_type)},
        timeout=120,
    )


def _split_rich_markdown(text, limit=RICH_MESSAGE_LIMIT):
    """Split Markdown while keeping fenced code blocks balanced."""
    fence = chr(96) * 3
    chunks, current, opened = [], "", None
    for line in str(text).splitlines(keepends=True):
        stripped = line.lstrip()
        is_fence = stripped.startswith(fence) or stripped.startswith("~~~")
        if len(current) + len(line) > limit and current and not (opened and is_fence):
            if opened:
                current += "\n" + opened[0]
            chunks.append(current)
            current = (opened[0] + opened[1] + "\n") if opened else ""
        current += line
        if is_fence:
            marker = stripped[:len(stripped) - len(stripped.lstrip(chr(96) + "~"))]
            info = stripped[len(marker):].strip()
            if opened is None:
                opened = (marker, info)
            elif marker[0] == opened[0][0] and len(marker) >= len(opened[0]):
                opened = None
    if current:
        if opened:
            current += "\n" + opened[0]
        chunks.append(current)
    return chunks or [""]


def _add_short_code_copy_buttons(markdown):
    """Telegram native copy buttons support up to 256 characters."""
    fence = chr(96) * 3
    pattern = re.compile(r"(?s)(" + re.escape(fence) + r"([A-Za-z0-9_+#.-]*)\n(.*?)" + re.escape(fence) + r")")

    def replace(match):
        code = match.group(3)
        if not code or len(code) > 256:
            return match.group(1)
        return match.group(1) + '\n<tg-button type="copy_text" text="' + html.escape(code, quote=True) + '">📋 Copy code</tg-button>'

    return pattern.sub(replace, markdown)


def _send_rich_markdown(chat_id, markdown):
    return _api("sendRichMessage", {
        "chat_id": chat_id,
        "rich_message": json.dumps({"markdown": markdown}, ensure_ascii=False),
    }, timeout=90)


def _markdown_preview_html(markdown):
    """Convert common Markdown to safe Telegram HTML for live group previews."""
    text = str(markdown or "")
    fence = chr(96) * 3
    code_blocks = []

    def hold_code(match):
        language = (match.group(1) or "").strip()
        code = match.group(2) or ""
        lang_attr = ' class="language-' + html.escape(language, quote=True) + '"' if re.fullmatch(r"[A-Za-z0-9_+-]{1,30}", language) else ""
        token = f"ZXCODEBLOCK{len(code_blocks)}ZX"
        code_blocks.append("<pre><code" + lang_attr + ">" + html.escape(code) + "</code></pre>")
        return token

    text = re.sub(
        r"(?s)" + re.escape(fence) + r"([A-Za-z0-9_+-]*)\n(.*?)(?:" + re.escape(fence) + r"|$)",
        hold_code,
        text,
    )
    text = html.escape(text)
    text = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"<b>\1</b>", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", text)
    text = re.sub(r"(?m)^\s*[-*]\s+", "• ", text)
    for index, block in enumerate(code_blocks):
        text = text.replace(f"ZXCODEBLOCK{index}ZX", block)
    return text


def _send_rich_fallback(chat_id, markdown):
    """Fallback that preserves headings, emphasis, inline code and code blocks."""
    converted = _markdown_preview_html(markdown)
    for offset in range(0, len(converted), MAX_MESSAGE):
        chunk = converted[offset:offset + MAX_MESSAGE]
        send_text(chat_id, chunk, parse_mode="HTML")


def _make_group_live_streamer(chat_id):
    """Show a live, editable answer preview in groups (draft API is private-only)."""
    try:
        placeholder = send_text(chat_id, "✍️ <b>ZenoAI is writing a response…</b>", parse_mode="HTML")
        message_id = (placeholder or {}).get("message_id")
    except Exception:
        log.debug("Could not create group live-preview message", exc_info=True)
        message_id = None

    state = {"text": "", "last": 0.0, "disabled": not bool(message_id)}

    def on_delta(delta):
        if state["disabled"]:
            return
        state["text"] += delta
        now = time.monotonic()
        if len(state["text"]) > RICH_MESSAGE_LIMIT or now - state["last"] < 0.9 or len(state["text"]) < 80:
            return
        preview = state["text"][-3500:]
        try:
            _api("editMessageText", {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": _markdown_preview_html(preview),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }, timeout=15)
            state["last"] = now
        except Exception:
            state["disabled"] = True
            log.debug("Group live preview unavailable; final rich response will still be sent", exc_info=True)

    def cleanup():
        if message_id:
            try:
                _api("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
            except Exception:
                log.debug("Could not remove group live preview", exc_info=True)

    on_delta.cleanup = cleanup
    return on_delta


def _make_rich_draft_streamer(chat_id, chat_type):
    """Throttle temporary rich previews; Telegram drafts are private-chat only."""
    if chat_type != "private":
        return None
    state = {"text": "", "last": 0.0, "disabled": False}
    draft_id = int(time.time() * 1000) % 2147483647 or 1

    def on_delta(delta):
        if state["disabled"]:
            return
        state["text"] += delta
        now = time.monotonic()
        if len(state["text"]) > RICH_MESSAGE_LIMIT or now - state["last"] < 0.8 or len(state["text"]) < 100:
            return
        preview = state["text"]
        fence = chr(96) * 3
        if preview.count(fence) % 2:
            preview += "\n" + fence
        try:
            _api("sendRichMessageDraft", {
                "chat_id": chat_id,
                "draft_id": draft_id,
                "rich_message": json.dumps({"markdown": preview}, ensure_ascii=False),
            }, timeout=15)
            state["last"] = now
        except Exception:
            state["disabled"] = True
            log.debug("Rich streaming preview unavailable", exc_info=True)

    return on_delta


def send_long_answer(chat_id, answer, user_prompt=""):
    answer = str(answer or "").strip()
    if not answer:
        send_text(chat_id, "I couldn't produce a response. Please try again.")
        return

    # Large or explicitly requested projects are delivered as one ZIP instead
    # of flooding the chat with thousands of lines. Small code stays copyable.
    artifact = _build_code_artifact(answer, user_prompt)
    if artifact:
        _, file_obj, file_count = artifact
        with zipfile.ZipFile(file_obj) as bundle:
            source_count = sum(1 for name in bundle.namelist() if name.lower() != "readme.md")
        fence = chr(96) * 3
        notes = re.sub(r"(?s)" + fence + r".*?" + fence, "", answer).strip()
        summary = (
            "📦 <b>Your project ZIP is ready.</b>\n"
            f"📁 Source files: <b>{source_count}</b>\n"
            "📘 A README.md is included with setup guidance.\n\n"
            "1. Download and extract the ZIP.\n"
            "2. Open the extracted folder in your code editor.\n"
            "3. Follow README.md to install dependencies and run the project.\n"
        )
        if notes:
            summary += "\n<b>Generation notes</b>\n" + html.escape(notes[:1800])
        send_text(chat_id, summary, parse_mode="HTML")
        _send_document(chat_id, file_obj, "zenoai_project.zip", "📦 Complete generated project + README")
        return

    # Small snippets and manageable multi-file answers remain in chat for easy copying.
    try:
        for chunk in _split_rich_markdown(_add_short_code_copy_buttons(answer)):
            _send_rich_markdown(chat_id, chunk)
    except Exception:
        log.warning("Rich Message delivery failed; using plain-text compatibility output", exc_info=True)
        _send_rich_fallback(chat_id, answer)

def send_project_build(chat_id, prompt):
    """Run manifest-first generation and deliver only a verified project ZIP."""
    progress_message = send_text(
        chat_id,
        "🧠 <b>Project Builder started</b>\n"
        "1/3 Planning the folder structure…",
        parse_mode="HTML",
    )
    message_id = (progress_message or {}).get("message_id")

    def update_progress(index, total, path):
        if not message_id or (index != 1 and index != total and index % 2):
            return
        text = (
            "🧠 <b>Building your project</b>\n"
            f"📄 Generating file <b>{index}/{total}</b>\n"
            f"<code>{html.escape(path[:180])}</code>\n"
            "Each file is generated separately; the ZIP is sent only after validation."
        )
        try:
            _api("editMessageText", {
                "chat_id": chat_id, "message_id": message_id,
                "text": text, "parse_mode": "HTML",
                "disable_web_page_preview": True,
            })
        except Exception:
            log.debug("Could not update project progress message", exc_info=True)

    try:
        result = build_project(prompt, on_progress=update_progress)
        archive = result["archive"]
        caption = (
            f"📦 {result['project_name']} — validated project ZIP\n"
            f"📁 Files: {result['file_count']}\n"
            "Includes a single organized project folder and README.md."
        )
        try:
            _api("editMessageText", {
                "chat_id": chat_id, "message_id": message_id,
                "text": "✅ <b>Project generated and ZIP integrity verified.</b>\n"
                        f"📁 Files: <b>{result['file_count']}</b>",
                "parse_mode": "HTML",
            })
        except Exception:
            pass
        _send_document(chat_id, archive, archive.name, caption, "application/zip")
    except AIProviderError:
        raise
    except Exception as exc:
        log.exception("Advanced project build failed")
        message = "⚠️ <b>Project was not packaged.</b>\n" + html.escape(str(exc)[:900])
        if message_id:
            try:
                _api("editMessageText", {
                    "chat_id": chat_id, "message_id": message_id,
                    "text": message, "parse_mode": "HTML",
                })
                return
            except Exception:
                pass
        send_text(chat_id, message, parse_mode="HTML")


def home_keyboard():
    """Zeno Empire home menu. Button styles are supported by Telegram Bot API 9.4+."""
    return {"inline_keyboard": [
        [
            {"text": "💻 Start coding", "callback_data": "mode_coding", "style": "primary"},
            {"text": "🧩 Debug code", "callback_data": "mode_debug", "style": "success"},
        ],
        [
            {"text": "📦 Analyze project", "callback_data": "mode_zip", "style": "primary"},
            {"text": "👤 Membership", "callback_data": "membership", "style": "success"},
        ],
        [
            {"text": "⚙️ Settings", "callback_data": "settings"},
            {"text": "📚 Help", "callback_data": "help"},
        ],
        [
            {"text": "ℹ️ About", "callback_data": "about"},
            {"text": "🧹 Clear chat", "callback_data": "clear", "style": "danger"},
        ],
    ]}


def admin_keyboard(owner=False):
    rows = [
        [
            {"text": "📊 Statistics", "callback_data": "adm_stats", "style": "primary"},
            {"text": "🛡 User tools", "callback_data": "adm_users"},
        ],
        [
            {"text": "📣 Announcement", "callback_data": "adm_broadcast", "style": "success"},
            {"text": "🩺 Service health", "callback_data": "adm_health"},
        ],
    ]
    if owner:
        rows.extend([
            [
                {"text": "👑 Admin list", "callback_data": "own_admins"},
                {"text": "🧠 AI controls", "callback_data": "own_ai", "style": "primary"},
            ],
            [
                {"text": "👤 Memberships", "callback_data": "own_membership", "style": "success"},
                {"text": "📢 Force join", "callback_data": "own_forcejoin"},
            ],
            [
                {"text": "🔧 Maintenance", "callback_data": "own_maintenance", "style": "danger"},
                {"text": "📜 Audit log", "callback_data": "own_audit"},
            ],
        ])
    rows.append([{"text": "⬅️ Main menu", "callback_data": "home"}])
    return {"inline_keyboard": rows}



def _force_join_entries():
    try:
        value = json.loads(get_setting("force_join_chats", "[]"))
        return value if isinstance(value, list) else []
    except (TypeError, ValueError):
        return []


def _force_join_prompt(chat_id, user_id, callback=None):
    entries = _force_join_entries()
    missing = []
    for entry in entries:
        try:
            member = _api("getChatMember", {"chat_id": entry["chat_id"], "user_id": int(user_id)})
            if member.get("status") not in {"member", "administrator", "creator"}:
                missing.append(entry)
        except Exception:
            log.exception("Force-join verification failed")
            send_text(chat_id, "⚠️ Membership verification is unavailable. Please contact the owner.")
            return False
    if not missing:
        return True
    rows = [[{"text": "📢 Join " + x.get("title", x["chat_id"]), "url": x["url"]}] for x in missing]
    rows.append([{"text": "🔄 I've joined — Verify", "callback_data": "verify_join"}])
    message = "🔒 <b>Join the required channels/groups to use ZenoAI.</b>"
    if callback:
        _replace_callback_message(callback, message, {"inline_keyboard": rows}, "HTML")
    else:
        send_text(chat_id, message, {"inline_keyboard": rows}, "HTML")
    return False


def _membership_text(user_id):
    item = get_membership(user_id)
    if item["plan"] == "trial":
        detail = "Trial requests left: <b>{}</b>\nExpires: <code>{} UTC</code>".format(item["trial_remaining"], html.escape(str(item["expires_at"])))
    elif item["plan"] == "granted":
        detail = "Expires: <code>{} UTC</code>\nAI requests: <b>Unlimited</b>".format(html.escape(str(item["expires_at"])))
    else:
        left = max(0, item["free_daily_limit"] - item["used_today"])
        detail = "Free requests left today: <b>{}/{}</b>".format(left, item["free_daily_limit"])
    return "👤 <b>Your ZenoAI membership</b>\n━━━━━━━━━━━━━━━━━━\nPlan: <b>{}</b>\n{}".format(item["plan"].capitalize(), detail)


def _membership_gate(chat_id, user_id):
    allowed, reason = consume_ai_request(user_id)
    if allowed:
        return True
    message = "🎁 Your trial allowance is finished. You are now on the Free plan." if reason == "trial_exhausted" else "⏳ Your Free daily limit is reached. Try tomorrow or contact the owner for access."
    send_text(chat_id, message + "\n\n" + _membership_text(user_id), home_keyboard(), "HTML")
    return False

def _welcome(message):
    user = message.get("from") or {}
    first_name = html.escape(user.get("first_name") or "there")
    text = (
        "⚡ <b>ZENO EMPIRE</b>\n"
        "<i>Powered by ZenoAI</i>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"<blockquote><b>Welcome, {first_name}!</b>\n"
        "Your personal AI workspace to plan, code, debug and understand software.</blockquote>\n"
        " <b>WHAT YOU CAN DO</b>\n"
        "💻 <b>Build</b> — generate code and project files\n"
        "🛠 <b>Debug</b> — understand errors and fix issues\n"
        "📦 <b>Analyze</b> — inspect ZIP and source files safely\n"
        "🧠 <b>Chat</b> — continue with conversation context\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<i>“Build with clarity. Debug with confidence. Keep creating.”</i>\n\n"
        "<b>Choose an action below</b> or send a message to begin."
    )
    keyboard = home_keyboard()
    if is_admin((message.get("from") or {}).get("id", 0)):
        keyboard["inline_keyboard"].insert(0, [
            {"text": "👑 Admin / Owner Panel", "callback_data": "admin_panel", "style": "primary"}
        ])
    send_text(message["chat"]["id"], text, keyboard, "HTML")


def _help(chat_id, callback=None):
    text = (
        "📚 <b>ZenoAI Help</b>\n━━━━━━━━━━━━━━━━━━\n"
        "💬 Chat: send a question or coding task.\n💻 Generate: describe your app and requirements.\n"
        "🛠 Debug: paste an error and related code.\n📦 Project review: upload a ZIP.\n"
        "📄 Source files: send code/text files directly.\n\n"
        "/start — dashboard\n/help — help\n/clear — clear chat\n/about — about\n"
        "/subscribe — receive bot announcements\n/unsubscribe — stop announcements\n"
        "Uploaded code is inspected as text and never executed."
    )
    if callback:
        _replace_callback_message(callback, text, home_keyboard(), "HTML")
    else:
        send_text(chat_id, text, home_keyboard(), "HTML")


def _download_telegram_file(file_id):
    meta = _api("getFile", {"file_id": file_id})
    file_path = meta.get("file_path", "")
    if not file_path or ".." in file_path.split("/"):
        raise ValueError("Telegram returned an invalid file path.")
    max_bytes = config.max_upload_mb * 1024 * 1024
    response = HTTP.get(f"{FILE_API}/{file_path}", stream=True, timeout=60)
    response.raise_for_status()
    chunks, total = [], 0
    for chunk in response.iter_content(64 * 1024):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"File is larger than the {config.max_upload_mb} MB upload limit.")
        chunks.append(chunk)
    return b"".join(chunks)


def _analyze_upload(message, document, session_id=None):
    chat_id = message["chat"]["id"]
    filename = document.get("file_name") or "uploaded-file"
    send_text(chat_id, "📥 <b>File received.</b> Downloading and checking its contents safely…", parse_mode="HTML")
    data = _download_telegram_file(document["file_id"])
    is_archive = filename.lower().endswith((".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz"))
    if filename.lower().endswith(".zip"):
        context, file_count, text_count = read_zip_bytes(data)
    elif filename.lower().endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        context, file_count, text_count = read_tar_bytes(data)
    else:
        context, _, _ = read_single_source(filename, data)
    if is_archive:
        task = ("Review this uploaded software project. Summarize its architecture, list confirmed issues by severity "
                "and file path, explain causes and provide concrete fixes. Mention unverified areas; do not claim tests ran. "
                f"Archive entries: {file_count}; text files included: {text_count}.")
    else:
        task = f"Review {filename}: explain its purpose, identify concrete bugs and risks, and suggest corrected code."
    send_text(chat_id, "🧠 <b>File read successfully.</b> ZenoAI is analyzing it now…", parse_mode="HTML")
    draft = _make_rich_draft_streamer(chat_id, (message.get("chat") or {}).get("type"))
    send_long_answer(chat_id, ask_ai(session_id or chat_id, task, extra_context=context, on_delta=draft), task)


def _admin_help(chat_id, owner, callback=None):
    lines = [
        "🛡 <b>Admin commands</b>",
        "/stats — bot statistics",
        "/ban USER_ID and /unban USER_ID",
        "/broadcast MESSAGE — send to opted-in subscribers",
    ]
    if owner:
        lines += [
            "", "👑 <b>Owner-only commands</b>",
            "/addadmin USER_ID and /removeadmin USER_ID",
            "/provider — open the provider button picker (or /provider apinex|xai|groq)",
            "/model — open the live APInex free-model picker; /model MODEL_ID sets a manual model",
            "/testai — test the active provider, model and behavior prompt",
            "/tokens NUMBER — set maximum response tokens (provider limits apply)",
            "/prompt TEXT — replace AI system instructions",
            "/maintenance on|off",
            "/grant USER_ID DAYS and /revoke USER_ID",
            "/forceadd CHAT_ID JOIN_URL", "/forceremove CHAT_ID", "/forcelist",
            "/limits TRIAL_DAYS TRIAL_REQUESTS FREE_DAILY_LIMIT",
            "/audit — recent administrative actions",
        ]
    lines += ["", "Use the dashboard buttons for quick status and control panels."]
    text = "\n".join(lines)
    if callback:
        _replace_callback_message(callback, text, admin_keyboard(owner), "HTML")
    else:
        send_text(chat_id, text, admin_keyboard(owner), "HTML")


def _admin_command(message, text, user_id):
    chat_id = message["chat"]["id"]
    owner = user_id == config.owner_id
    parts = text.split(maxsplit=1)
    command = parts[0].split("@", 1)[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    if command == "/admin":
        _admin_help(chat_id, owner)
    elif command == "/stats":
        s = stats()
        m = membership_stats()
        send_text(chat_id, f"📊 <b>ZenoAI statistics</b>\nUsers: {s['users']}\nSubscribers: {s['subscribers']}\nBanned: {s['banned']}\nAdmins: {s['admins']}\nAI messages stored: {s['messages']}\n\n👤 <b>Memberships</b>\nTrial: {m['trial']}\nGranted: {m['granted']}\nFree: {m['free']}\nExpired: {m['expired']}", parse_mode="HTML")
    elif command in {"/ban", "/unban"}:
        if not arg.isdigit():
            send_text(chat_id, f"Usage: {command} USER_ID")
            return
        target = int(arg)
        if target == config.owner_id:
            send_text(chat_id, "⛔ Owner account cannot be banned.")
            return
        if is_admin(target) and not owner:
            send_text(chat_id, "⛔ Admins cannot ban another admin.")
            return
        set_banned(user_id, target, command == "/ban")
        send_text(chat_id, f"✅ User {target} {'banned' if command == '/ban' else 'unbanned'}.")
    elif command == "/broadcast":
        if not arg:
            send_text(chat_id, "Usage: /broadcast Your announcement text")
            return
        recipients = subscribers()
        send_text(chat_id, f"📣 Sending to {len(recipients)} users who opted in…")
        sent = failed = 0
        for target in recipients:
            try:
                send_text(target, "📣 <b>ZenoAI announcement</b>\n\n" + html.escape(arg), parse_mode="HTML")
                sent += 1
                time.sleep(0.12)
            except Exception:
                failed += 1
        send_text(chat_id, f"✅ Announcement finished. Delivered: {sent}; failed: {failed}.")
    elif command == "/addadmin" and owner:
        if not arg.isdigit():
            send_text(chat_id, "Usage: /addadmin USER_ID")
            return
        add_admin(user_id, int(arg))
        send_text(chat_id, f"✅ Admin access granted to {arg}.")
    elif command == "/removeadmin" and owner:
        if not arg.isdigit():
            send_text(chat_id, "Usage: /removeadmin USER_ID")
            return
        remove_admin(user_id, int(arg))
        send_text(chat_id, f"✅ Admin access removed from {arg}.")
    elif command == "/testai" and owner:
        provider = get_current_provider()
        send_text(chat_id, f"🧪 Testing {html.escape(provider)} with the active model and behavior prompt…")
        try:
            provider, model, answer = test_ai()
            send_text(chat_id, f"✅ <b>{html.escape(provider)} test successful</b>\nModel: <code>{html.escape(model)}</code>\nResponse: {html.escape(answer[:500])}", parse_mode="HTML")
        except AIProviderError as exc:
            send_text(chat_id, exc.telegram_message(), parse_mode="HTML")
        except Exception:
            log.exception("Owner AI provider test failed")
            send_text(chat_id, "⚠️ AI provider test failed before a response. Check Render logs.")
    elif command == "/provider" and owner:
        if not arg:
            send_text(
                chat_id,
                "🎛 <b>Choose your AI provider</b>\n━━━━━━━━━━━━━━━━━━\n"
                "Tap a provider to switch instantly. Your model settings for each provider are saved separately.",
                _provider_picker_keyboard(),
                "HTML",
            )
            return
        provider = arg.lower()
        if provider not in {"apinex", "xai", "groq"}:
            send_text(chat_id, "Open /provider without arguments to choose from the buttons.")
            return
        if not is_provider_configured(provider):
            required = {"apinex": "APINEX_API_KEY", "xai": "XAI_API_KEY", "groq": "GROQ_API_KEY"}[provider]
            send_text(chat_id, f"⚠️ {provider} is not configured. Add {required} in Render environment variables, then restart the service.")
            return
        set_setting("provider", provider, user_id)
        send_text(
            chat_id,
            f"✅ <b>Active provider: {html.escape(provider)}</b>\n"
            f"🤖 Model: <code>{html.escape(get_model_for_provider(provider))}</code>\n"
            "Choose another provider below whenever you want to switch.",
            _provider_picker_keyboard(),
            "HTML",
        )
    elif command == "/model" and owner:
        if not arg:
            try:
                _send_apinex_model_picker(chat_id)
            except Exception as exc:
                log.warning("Could not load APInex model catalog: %s", exc)
                send_text(
                    chat_id,
                    "⚠️ Could not load APInex free models. Check APINEX_API_KEY and try /model again.\n"
                    + html.escape(str(exc)[:300]),
                    parse_mode="HTML",
                )
            return
        if len(arg) > 120 or any(ch.isspace() for ch in arg):
            send_text(chat_id, "Usage: /model or /model provider-model-id")
            return
        provider = get_current_provider()
        set_setting(f"model:{provider}", arg, user_id)
        if provider == "apinex":
            set_setting("model", arg, user_id)
        send_text(chat_id, f"✅ {html.escape(provider)} model updated to <code>{html.escape(arg)}</code>.", parse_mode="HTML")
    elif command == "/tokens" and owner:
        if not arg.isdigit() or not (1024 <= int(arg) <= 32000):
            send_text(chat_id, "Usage: /tokens 16000 (allowed range: 1024–32000; the API model may enforce a lower limit).")
            return
        set_setting("max_tokens", int(arg), user_id)
        send_text(chat_id, f"✅ Maximum response length set to {int(arg):,} tokens. The provider/model limit still applies.")
    elif command == "/prompt" and owner:
        if not arg:
            send_text(chat_id, "Usage: /prompt Paste your full AI behaviour instructions")
            return
        if len(arg) > 20000:
            send_text(chat_id, "Prompt is too long (maximum 20,000 characters).")
            return
        set_setting("system_prompt", arg, user_id)
        send_text(chat_id, "✅ AI behaviour instructions updated.")
    elif command == "/maintenance" and owner:
        value = arg.lower()
        if value not in {"on", "off"}:
            send_text(chat_id, "Usage: /maintenance on|off")
            return
        set_setting("maintenance", value, user_id)
        send_text(chat_id, f"🔧 Maintenance mode: {value.upper()}")

    elif command == "/grant" and owner:
        values = arg.split()
        if len(values) != 2 or not values[0].isdigit() or not values[1].isdigit():
            send_text(chat_id, "Usage: /grant USER_ID DAYS")
            return
        grant_membership(user_id, int(values[0]), int(values[1]))
        send_text(chat_id, "Granted {} days to {}.".format(values[1], values[0]))
    elif command == "/revoke" and owner:
        if not arg.isdigit():
            send_text(chat_id, "Usage: /revoke USER_ID")
            return
        revoke_membership(user_id, int(arg))
        send_text(chat_id, "Access revoked for {}.".format(arg))

    elif command == "/limits" and owner:
        values = arg.split()
        if len(values) != 3 or not all(x.isdigit() for x in values):
            send_text(chat_id, "Usage: /limits TRIAL_DAYS TRIAL_REQUESTS FREE_DAILY_LIMIT")
            return
        days, trial_requests, free_daily = map(int, values)
        if not (1 <= days <= 365 and 1 <= trial_requests <= 10000 and 0 <= free_daily <= 1000):
            send_text(chat_id, "Limits: trial days 1–365, trial requests 1–10000, free daily 0–1000.")
            return
        set_setting("trial_days", days, user_id)
        set_setting("trial_requests", trial_requests, user_id)
        set_setting("free_daily_limit", free_daily, user_id)
        send_text(chat_id, "✅ New-user trial and Free plan limits updated. Existing memberships keep their current expiry and trial balance.")
    elif command == "/forceadd" and owner:
        values = arg.split(maxsplit=1)
        if len(values) != 2 or not (values[0].startswith("@") or values[0].lstrip("-").isdigit()) or not values[1].startswith("https://t.me/"):
            send_text(chat_id, "Usage: /forceadd @channel https://t.me/channel")
            return
        entries = _force_join_entries()
        if any(str(x.get("chat_id")).lower() == values[0].lower() for x in entries):
            send_text(chat_id, "Already configured.")
            return
        entries.append({"chat_id": values[0], "url": values[1], "title": values[0]})
        set_setting("force_join_chats", json.dumps(entries), user_id)
        send_text(chat_id, "Added. Make the bot an administrator there so Telegram can verify membership.")
    elif command == "/forceremove" and owner:
        if not arg:
            send_text(chat_id, "Usage: /forceremove @channel")
            return
        entries = [x for x in _force_join_entries() if str(x.get("chat_id")).lower() != arg.lower()]
        set_setting("force_join_chats", json.dumps(entries), user_id)
        send_text(chat_id, "Force-join destination removed.")
    elif command == "/forcelist" and owner:
        entries = _force_join_entries()
        body = "\n".join("• {} — {}".format(x.get("chat_id"), x.get("url")) for x in entries) or "No force-join destinations configured."
        send_text(chat_id, "📢 <b>Force-join destinations</b>\n" + html.escape(body), parse_mode="HTML")
    elif command == "/audit" and owner:
        rows = recent_audit()
        body = "\n".join(f"#{r['id']} actor={r['actor_id']} {r['action']} target={r['target_id'] or '-'}" for r in rows) or "No audit entries yet."
        send_text(chat_id, "📜 <b>Recent audit log</b>\n" + html.escape(body), parse_mode="HTML")
    else:
        send_text(chat_id, "⛔ This command is owner-only or unavailable.")


def _is_group_chat(chat):
    return (chat or {}).get('type') in {'group', 'supergroup'}

def _group_session_id(group_id, user_id):
    import hashlib
    raw = f'zeno-group:{int(group_id)}:{int(user_id)}'.encode('utf-8')
    value = int.from_bytes(hashlib.sha256(raw).digest()[:8], 'big') & ((1 << 62) - 1)
    return -(value or 1)

def _bot_username():
    global _BOT_USERNAME
    if _BOT_USERNAME is None:
        me = _api('getMe')
        _BOT_USERNAME = str(me.get('username') or '').lstrip('@').lower()
    return _BOT_USERNAME

def _is_group_trigger(message):
    text = str(message.get('text') or message.get('caption') or '')
    username = _bot_username()
    if username and re.search(r'(?i)(?<![A-Za-z0-9_])@' + re.escape(username) + r'\b', text):
        return True
    reply = message.get('reply_to_message') or {}
    sender = reply.get('from') or {}
    return bool(sender.get('is_bot') and username and str(sender.get('username') or '').lower() == username)

def _strip_group_mention(text):
    username = _bot_username()
    if username:
        text = re.sub(r'(?i)(?<![A-Za-z0-9_])@' + re.escape(username) + r'\b', '', str(text))
    return text.strip(' \n\t,:')

def _is_group_admin(chat_id, user_id):
    if is_admin(user_id):
        return True
    try:
        member = _api('getChatMember', {'chat_id': chat_id, 'user_id': int(user_id)})
        return member.get('status') in {'administrator', 'creator'}
    except Exception:
        log.warning('Could not verify Telegram group administrator %s in %s', user_id, chat_id, exc_info=True)
        return False

def _group_help(chat_id):
    username = _bot_username()
    mention = '@' + username if username else 'the bot'
    send_text(chat_id,
        '🤖 <b>ZenoAI group assistant</b>\n━━━━━━━━━━━━━━━━━━\n'
        + 'Mention ' + html.escape(mention) + ' or reply to one of my messages to ask a coding question.\n'
        'You can also mention me in a message with a ZIP/source file caption.\n\n'
        '/groupstatus — check whether AI replies are enabled\n'
        '/groupmode on|off — group admins can enable or pause AI\n'
        '/groupclear — clear your own conversation memory in this group\n'
        'I stay quiet during normal group conversation.', parse_mode='HTML')

def _handle_group_message(message):
    chat = message.get('chat') or {}
    chat_id = int(chat['id'])
    user = message.get('from') or {}
    user_id = int(user['id'])
    register_group(chat, user_id)
    text = str(message.get('text') or message.get('caption') or '').strip()
    command = text.split(maxsplit=1)[0].split('@', 1)[0].lower() if text.startswith('/') else ''
    arg = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ''
    group = get_group(chat_id) or {'enabled': 1}
    if command in {'/start', '/grouphelp', '/help'}:
        _group_help(chat_id)
        return
    if command == '/groupstatus':
        enabled = bool(group.get('enabled', 1))
        send_text(chat_id, '🟢 Group AI is enabled.' if enabled else '⏸ Group AI is paused.')
        return
    if command == '/groupmode':
        if not _is_group_admin(chat_id, user_id):
            send_text(chat_id, '⛔ Only this Telegram group\'s administrators can change group AI settings.')
            return
        if arg.lower() not in {'on', 'off'}:
            send_text(chat_id, 'Usage: /groupmode on or /groupmode off')
            return
        set_group_enabled(chat_id, arg.lower() == 'on', user_id)
        send_text(chat_id, '✅ ZenoAI group replies are now ' + ('enabled.' if arg.lower() == 'on' else 'paused.'))
        return
    if command == '/groupclear':
        clear_history(_group_session_id(chat_id, user_id))
        send_text(chat_id, '🧹 Your ZenoAI conversation memory in this group has been cleared.')
        return
    if command:
        if command in {'/provider', '/model', '/admin', '/stats', '/ban', '/unban', '/broadcast', '/addadmin', '/removeadmin'}:
            send_text(chat_id, '🔐 Provider and owner controls are available in the bot\'s private chat. Use /grouphelp for group commands.')
        return
    if not bool(group.get('enabled', 1)) or not _is_group_trigger(message):
        return
    prompt = _strip_group_mention(text)
    if not prompt and not message.get('document'):
        send_text(chat_id, 'Tell me what you need help with after mentioning me, or reply to one of my messages.')
        return
    if get_setting('maintenance', 'off') == 'on' and not is_admin(user_id):
        send_text(chat_id, '🛠 ZenoAI is temporarily under maintenance.')
        return
    if not is_admin(user_id) and not _membership_gate(chat_id, user_id):
        return
    document = message.get('document')
    try:
        if document:
            _analyze_upload({**message, 'chat': chat}, document, _group_session_id(chat_id, user_id))
            return
        if is_project_build_request(prompt):
            send_project_build(chat_id, prompt)
            return
        session_id = _group_session_id(chat_id, user_id)
        live_preview = _make_group_live_streamer(chat_id)
        try:
            answer = ask_ai(session_id, prompt, on_delta=live_preview)
            send_long_answer(chat_id, answer, prompt)
        finally:
            live_preview.cleanup()
    except AIProviderError as exc:
        send_text(chat_id, exc.telegram_message(), parse_mode='HTML')
    except Exception:
        log.exception('Group AI response failed')
        send_text(chat_id, '⚠️ I could not process that group request. Please try again.')

def _handle_my_chat_member(update):
    chat = update.get('chat') or {}
    if not _is_group_chat(chat):
        return
    new_member = update.get('new_chat_member') or {}
    status = new_member.get('status')
    register_group(chat, (update.get('from') or {}).get('id'))
    if status in {'member', 'administrator'}:
        set_group_enabled(chat['id'], True, (update.get('from') or {}).get('id') or config.owner_id)
        send_text(chat['id'], '👋 <b>ZenoAI is ready to help this group.</b>\nMention me or reply to one of my messages for coding help. Use /grouphelp to see commands. I stay quiet otherwise.', parse_mode='HTML')
    elif status in {'left', 'kicked'}:
        set_group_enabled(chat['id'], False, (update.get('from') or {}).get('id') or config.owner_id)

def _handle_message(message):
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    user = message.get("from") or {}
    user_id = user.get("id")
    if not chat_id or not user_id:
        return
    register_user(user)
    if is_banned(user_id):
        send_text(chat_id, '⛔ Your access to this bot is currently restricted.')
        return
    if _is_group_chat(chat):
        _handle_group_message(message)
        return
    text = (message.get("text") or message.get("caption") or "").strip()
    if text.startswith("/start"):
        _welcome(message)
        return
    if text.startswith("/help"):
        _help(chat_id)
        return
    if text.startswith("/subscribe"):
        set_subscription(user_id, True)
        send_text(chat_id, "🔔 You are subscribed to ZenoAI announcements.")
        return
    if text.startswith("/unsubscribe"):
        set_subscription(user_id, False)
        send_text(chat_id, "🔕 You will no longer receive announcements.")
        return
    if text.startswith("/clear"):
        clear_history(chat_id)
        send_text(chat_id, "🧹 Chat context cleared. Start a fresh conversation!", home_keyboard())
        return
    if text.startswith("/about"):
        send_text(chat_id, f"✨ <b>{html.escape(config.bot_name)}</b>\nAI coding assistant powered by APInex.", home_keyboard(), "HTML")
        return
    if text.startswith("/membership"):
        send_text(chat_id, _membership_text(user_id), home_keyboard(), "HTML")
        return
    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text else ""
    if command in {
        "/admin", "/stats", "/ban", "/unban", "/broadcast", "/addadmin",
        "/removeadmin", "/provider", "/model", "/tokens", "/prompt", "/maintenance", "/audit", "/testai",
        "/grant", "/revoke", "/forceadd", "/forceremove", "/forcelist", "/limits"
    }:
        if not is_admin(user_id):
            send_text(chat_id, "⛔ You do not have permission to use administrative commands.")
            return
        _admin_command(message, text, user_id)
        return
    if get_setting("maintenance", "off") == "on" and not is_admin(user_id):
        send_text(chat_id, "🛠 ZenoAI is temporarily under maintenance. Please try again later.")
        return
    if not is_admin(user_id) and not _force_join_prompt(chat_id, user_id):
        return
    document = message.get("document")
    if document:
        try:
            if not is_admin(user_id) and not _membership_gate(chat_id, user_id):
                return
            _analyze_upload(message, document)
        except Exception as exc:
            log.exception("Document analysis failed")
            send_text(chat_id, f"⚠️ I couldn't analyze that file: {str(exc)[:700]}")
        return
    if not text:
        send_text(chat_id, "Please send a text prompt or upload a ZIP/source file. Use /help for supported features.")
        return
    try:
        if not is_admin(user_id) and not _membership_gate(chat_id, user_id):
            return
        if is_project_build_request(text):
            send_project_build(chat_id, text)
            return
        draft = _make_rich_draft_streamer(chat_id, chat.get("type"))
        answer = ask_ai(chat_id, text, on_delta=draft)
        send_long_answer(chat_id, answer, text)
    except AIProviderError as exc:
        log.warning("AI request failed: model=%s phase=%s status=%s request_id=%s detail=%s",
                    exc.model, exc.phase, exc.status_code, exc.request_id, exc.detail)
        send_text(chat_id, exc.telegram_message(), parse_mode="HTML")
    except Exception:
        log.exception("AI response failed before a classified provider error")
        send_text(chat_id, "⚠️ ZenoAI encountered an internal error. The owner can run /testai and check Render logs.")


def _handle_callback(callback):
    callback_id = callback.get("id")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    user_id = (callback.get("from") or {}).get("id")
    data = callback.get("data", "")
    try:
        if callback_id:
            _api("answerCallbackQuery", {"callback_query_id": callback_id})
        if not chat_id or not user_id:
            return
        register_user(callback.get("from") or {})
        owner = user_id == config.owner_id
        admin = is_admin(user_id)

        def render(text, reply_markup=None, parse_mode=None):
            if reply_markup is None:
                reply_markup = admin_keyboard(owner) if admin else home_keyboard()
            return _replace_callback_message(callback, text, reply_markup, parse_mode)

        if is_banned(user_id):
            render("⛔ Your access is restricted.")
            return
        if data.startswith(("adm_", "own_")) and not admin:
            render( "⛔ Administrative access required.")
            return
        if data.startswith("own_") and not owner:
            render( "⛔ Owner-only control.")
            return
        if data == "admin_panel":
            _admin_help(chat_id, owner, callback=callback)
        elif data == "home":
            render( f"✨ <b>{html.escape(config.bot_name)}</b>\nChoose what you'd like to do.", home_keyboard(), "HTML")
        elif data == "help":
            _help(chat_id, callback=callback)
        elif data == "about":
            render( f"✨ <b>{html.escape(config.bot_name)}</b>\nAI coding assistant powered by APInex.", home_keyboard(), "HTML")
        elif data == "membership":
            render( _membership_text(user_id), home_keyboard(), "HTML")
        elif data == "verify_join":
            if _force_join_prompt(chat_id, user_id, callback=callback):
                render( "Membership verified. You can now use ZenoAI.", home_keyboard())
        elif data == "settings":
            provider = get_current_provider()
            model = get_model_for_provider(provider)
            render( f"⚙️ <b>Settings</b>\nAI API: <b>{html.escape(provider)}</b>\nModel: <code>{html.escape(model)}</code>\nMemory: {config.max_context_messages} messages\nResponse limit: {int(get_setting('max_tokens', config.ai_max_tokens)):,} tokens\nUpload limit: {config.max_upload_mb} MB", {
                "inline_keyboard": [[{"text": "🧹 Clear chat", "callback_data": "clear"}], [{"text": "⬅️ Home", "callback_data": "home"}]]
            }, "HTML")
        elif data == "clear":
            clear_history(chat_id)
            render( "🧹 Conversation context cleared.", home_keyboard())
        elif data == "mode_coding":
            render( "💻 Describe the app, language, features and output you need.")
        elif data == "mode_debug":
            render( "🛠 Send the full error message and related code.")
        elif data == "mode_zip":
            render( "📦 <b>Project analysis</b>\nUpload a ZIP/TAR project archive, or send one source file directly (for example: .py, .js, .ts, .java, .dart, .html, .css, .json).\n\nI'll read supported files as text, inspect the code, and never execute uploaded files.", parse_mode="HTML")
        elif data in {"adm_stats", "adm_health"}:
            if data == "adm_stats":
                s = stats()
                render( f"📊 Users: {s['users']}\nSubscribers: {s['subscribers']}\nBanned: {s['banned']}\nAdmins: {s['admins']}\nStored messages: {s['messages']}")
            else:
                render( "🩺 Bot process is responding. Render health endpoint: /health")
        elif data == "adm_users":
            render( "🛡 User management commands:\n/ban USER_ID\n/unban USER_ID\n/stats")
        elif data == "adm_broadcast":
            render( "📣 Send /broadcast MESSAGE to announce to users who explicitly subscribed with /subscribe.")
        elif data == "own_admins":
            rows = list_admins()
            body = "\n".join(f"• {r['user_id']} (added by {r['added_by']})" for r in rows) or "No additional admins."
            render( "👑 <b>Admins</b>\n" + html.escape(body) + "\n\n/addadmin USER_ID\n/removeadmin USER_ID", parse_mode="HTML")
        elif data == "own_membership":
            m = membership_stats()
            render( "👤 <b>Membership overview</b>\nTrial: {}\nGranted: {}\nFree: {}\nExpired: {}\n\n/grant USER_ID DAYS\n/revoke USER_ID".format(m["trial"], m["granted"], m["free"], m["expired"]), parse_mode="HTML")
        elif data == "own_forcejoin":
            entries = _force_join_entries()
            body = "\n".join("{} — {}".format(x.get("chat_id"), x.get("url")) for x in entries) or "No required channels/groups configured."
            render( "📢 <b>Force-join management</b>\n{}\n\n/forceadd @channel https://t.me/channel\n/forceremove @channel\n/forcelist\n\nThe bot must be an administrator in every required destination.".format(html.escape(body)), parse_mode="HTML")
        elif data == "own_ai":
            provider = get_current_provider()
            model = get_model_for_provider(provider)
            render(
                "🧠 <b>ZenoAI engine control</b>\n━━━━━━━━━━━━━━━━━━\n"
                f"⚡ Active provider: <b>{html.escape(provider)}</b>\n"
                f"🤖 Active model: <code>{html.escape(model)}</code>\n\n"
                "Switch providers or open the APInex free-model library below. "
                "Each provider keeps its own saved model.",
                _provider_picker_keyboard(),
                "HTML",
            )
        elif data == "own_models":
            try:
                _send_apinex_model_picker(chat_id, callback=callback)
            except Exception as exc:
                log.warning("Could not load APInex model catalog: %s", exc)
                render( "⚠️ Could not load APInex models. Check APINEX_API_KEY and retry.", parse_mode="HTML")
        elif data.startswith("own_model_page_"):
            try:
                _send_apinex_model_picker(chat_id, int(data.rsplit("_", 1)[1]), callback=callback)
            except Exception:
                log.exception("APInex model page could not be loaded")
                render( "⚠️ Could not refresh APInex models. Please try /model again.")
        elif data.startswith("own_model_select_"):
            try:
                index = int(data.rsplit("_", 1)[1])
                models = _fetch_apinex_free_models()
                if index < 0 or index >= len(models):
                    raise ValueError("That model is no longer in the live APInex catalog. Refresh the list.")
                selected = models[index]["id"]
                set_setting("provider", "apinex", user_id)
                set_setting("model:apinex", selected, user_id)
                set_setting("model", selected, user_id)
                render(
                    "✅ <b>APInex model activated</b>\n"
                    f"🤖 Model: <code>{html.escape(selected)}</code>\n"
                    "⚡ Active provider: <b>APInex</b>\n\n"
                    "Your next message will use this model.",
                    _provider_picker_keyboard(),
                    "HTML",
                )
            except Exception as exc:
                log.warning("APInex model selection failed: %s", exc)
                render( "⚠️ Could not activate that model: " + html.escape(str(exc)[:250]), parse_mode="HTML")
        elif data in {"own_provider_apinex", "own_provider_xai", "own_provider_groq"}:
            provider = "apinex" if data.endswith("apinex") else "xai" if data.endswith("xai") else "groq"
            if not is_provider_configured(provider):
                required = {"apinex": "APINEX_API_KEY", "xai": "XAI_API_KEY", "groq": "GROQ_API_KEY"}[provider]
                render( f"⚠️ {provider} is not configured. Add {required} in Render environment variables.")
            else:
                set_setting("provider", provider, user_id)
                render(
                    f"✅ <b>Active provider: {html.escape(provider)}</b>\n"
                    f"🤖 Model: <code>{html.escape(get_model_for_provider(provider))}</code>\n\n"
                    "You can switch again using the provider buttons.",
                    _provider_picker_keyboard(),
                    "HTML",
                )
        elif data == "own_maintenance":
            state = get_setting("maintenance", "off")
            render( f"🔧 Maintenance is currently {state.upper()}.\nUse /maintenance on or /maintenance off.")
        elif data == "own_audit":
            rows = recent_audit()
            body = "\n".join(f"#{r['id']} {r['actor_id']} {r['action']} -> {r['target_id'] or '-'}" for r in rows) or "No audit records."
            render( "📜 <b>Audit log</b>\n" + html.escape(body), parse_mode="HTML")
        else:
            render( "Menu option unavailable. Use /start.")
    except Exception:
        log.exception("Callback handling failed")

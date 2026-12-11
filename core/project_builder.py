"""Manifest-first, file-by-file project generation and verified ZIP packaging."""
import io, json, logging, re, zipfile
from config import config
from core.ai import AIProviderError, _completion_token_args, _content_to_text, _get_client, _provider_error, get_current_provider, get_model_for_provider
log = logging.getLogger("zeno.project_builder")
MAX_PROJECT_FILES = 20
MAX_FILE_BYTES = 512 * 1024
MAX_PROJECT_BYTES = 4 * 1024 * 1024
TRIGGER = re.compile(r"\b(build|create|generate|develop|implement|make)\b.*\b(project|application|app|website|web\s*app|dashboard|bot|api|backend|frontend|full[- ]stack)\b", re.I | re.S)
PART = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
SPECIAL = {"dockerfile", "makefile", "procfile", "justfile", "license", ".gitignore", ".dockerignore", ".env.example"}

def is_project_build_request(prompt):
    return bool(TRIGGER.search(str(prompt or "")))

def safe_project_path(value):
    raw = str(value or "").replace("\\", "/").strip().strip(chr(96)).strip("'").strip(chr(34))
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw) or "\x00" in raw:
        return None
    parts = raw.split("/")
    if any(part in {"", ".", ".."} or not PART.fullmatch(part) for part in parts):
        return None
    if "." not in parts[-1].lower() and parts[-1].lower() not in SPECIAL:
        return None
    return "/".join(parts)

def _complete(provider, model, messages, limit, phase):
    try:
        response = _get_client(provider).chat.completions.create(model=model, messages=messages, **_completion_token_args(provider, limit), temperature=0.2)
        choice = response.choices[0]
        return _content_to_text(choice.message.content), getattr(choice, "finish_reason", None)
    except AIProviderError:
        raise
    except Exception as exc:
        raise _provider_error(exc, model, phase, provider) from exc

def _json_object(raw):
    value = str(raw or "").strip()
    fence = chr(96) * 3
    if value.startswith(fence):
        value = re.sub(r"^" + re.escape(fence) + r"(?:json)?\s*", "", value, flags=re.I)
        value = re.sub(r"\s*" + re.escape(fence) + r"$", "", value)
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        start, end = value.find("{"), value.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("The model did not return a valid project plan.")
        try:
            return json.loads(value[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError("The project plan was malformed. Retry with a smaller scope.") from exc

def _plan(prompt, provider, model):
    """Create a compact manifest, retrying with a smaller schema if output is cut off.

    Planning is deliberately separated from file generation. A truncated plan
    must never abort a project that could be planned with a concise manifest.
    """
    user_requirements = str(prompt or "").strip()[:12000]
    attempts = [
        {
            "tokens": 3000,
            "max_files": MAX_PROJECT_FILES,
            "system": (
                "You are a senior software architect. Return ONLY compact valid JSON. "
                "Schema: {\"project_name\":string,\"summary\":string,"
                "\"files\":[{\"path\":string,\"purpose\":string}],"
                "\"setup\":string,\"run\":string}. "
                "Plan a complete, coherent, runnable implementation satisfying ALL user requirements. "
                "Include required frontend, backend, database integration, config, dependency manifests, "
                "entry points and README. Use conventional nested paths. Keep purpose to 3-8 words, "
                "summary/setup/run concise. No markdown, commentary, code, optional variants or explanations. "
                f"At most {MAX_PROJECT_FILES} essential files. Exclude secrets, binaries, caches, node_modules and venv."
            ),
        },
        {
            "tokens": 3800,
            "max_files": 16,
            "system": (
                "Return ONLY one compact JSON object, no markdown. Keys: project_name, summary, files, setup, run. "
                "files is [{path,purpose}]. Design a complete runnable project matching every user feature. "
                "Use the fewest sensible modules, combining closely related code when appropriate. "
                "Include frontend, backend, database, dependency/config files and README. "
                "Keep purpose values under 6 words and other text brief. "
                "Do not include explanations, code, alternatives, secrets, binaries or generated folders. "
                "Maximum 16 files."
            ),
        },
        {
            "tokens": 3800,
            "max_files": 12,
            "system": (
                "Output ONLY compact valid JSON with project_name, summary, files, setup, run. "
                "files must be [{path,purpose}]. Preserve all requested functionality using a minimal "
                "but complete file layout; combine modules where sensible. Include the app entry point, "
                "database layer, UI, configuration, dependency file and README. "
                "Keep every string short. No markdown or commentary. Maximum 12 files."
            ),
        },
    ]
    last_error = None
    for attempt_no, attempt in enumerate(attempts, 1):
        messages = [
            {"role": "system", "content": attempt["system"]},
            {"role": "user", "content": user_requirements},
        ]
        raw, reason = _complete(
            provider, model, messages, attempt["tokens"],
            "project planning attempt " + str(attempt_no),
        )
        if reason == "length":
            last_error = "The project plan was cut off."
            log.warning(
                "Project manifest planning was truncated (attempt %s/%s, provider=%s, model=%s)",
                attempt_no, len(attempts), provider, model,
            )
            continue
        try:
            plan = _json_object(raw)
            if not isinstance(plan, dict) or not isinstance(plan.get("files"), list):
                raise ValueError("The model returned an incomplete project plan.")
            name = re.sub(
                r"[^A-Za-z0-9_-]+", "-",
                str(plan.get("project_name") or "ZenoAI-Project"),
            ).strip("-_")
            plan["project_name"] = (name or "ZenoAI-Project")[:60]
            files, seen = [], set()
            for item in plan["files"]:
                if not isinstance(item, dict):
                    continue
                path = safe_project_path(item.get("path"))
                if path and path not in seen:
                    seen.add(path)
                    files.append({
                        "path": path,
                        "purpose": str(item.get("purpose") or "Project module")[:180],
                    })
            if "README.md" not in seen:
                files.append({
                    "path": "README.md",
                    "purpose": "Project overview and setup instructions",
                })
            if len(files) > MAX_PROJECT_FILES or not files:
                raise ValueError("The project plan must contain between 1 and 20 valid files.")
            plan["files"] = files
            plan["summary"] = str(plan.get("summary") or "Generated project")[:1000]
            plan["setup"] = str(plan.get("setup") or "Install dependencies using the included manifest.")[:1500]
            plan["run"] = str(plan.get("run") or "See the entry point and README.")[:1500]
            return plan
        except (ValueError, TypeError) as exc:
            last_error = str(exc)
            log.warning(
                "Project manifest was invalid (attempt %s/%s): %s",
                attempt_no, len(attempts), last_error,
            )
    raise ValueError(
        "ZenoAI couldn't finish the project plan after 3 compact planning attempts. "
        "No files or ZIP were created. Please retry once; if it repeats, the selected AI model "
        "is not returning complete JSON within its output limit. Try another configured provider/model."
    )

def _readme(plan, paths):
    listing = "\\n".join("- " + path for path in paths)
    setup = str(plan.get("setup") or "Install dependencies using the included manifest.")
    run = str(plan.get("run") or "See the entry point and README for run instructions.")
    return (
        "# " + plan["project_name"] + "\\n\\n" + plan["summary"] + "\\n\\n"
        "## Files\\n\\n" + listing + "\\n\\n## Setup\\n\\n" + setup +
        "\\n\\n## Run\\n\\n" + run +
        "\\n\\n## Security\\n\\nNever commit API keys, passwords, tokens or private data. "
        "Copy .env.example to .env when provided and add your own values locally.\\n"
    )

def _file_contents(prompt, plan, target, generated, provider, model):
    manifest = "\n".join("- " + f["path"] + ": " + f["purpose"] for f in plan["files"])
    prior, budget = [], 6000
    for path, content in reversed(list(generated.items())):
        if budget <= 0:
            break
        part = content[:min(1300, budget)]
        prior.append("--- " + path + " ---\n" + part)
        budget -= len(part)
    prior.reverse()
    messages = [
        {"role": "system", "content": "Implement ONE file in a multi-file project. Output ONLY complete raw file contents. No Markdown fences, explanations, TODOs, placeholders, ellipses or omitted sections. Keep imports, identifiers, routes and configuration consistent with the manifest and prior files. Never include real credentials."},
        {"role": "user", "content": "USER REQUIREMENTS:\n" + str(prompt)[:9000] + "\n\nPROJECT: " + plan["project_name"] + "\nSUMMARY: " + plan["summary"] + "\n\nFULL FILE MANIFEST:\n" + manifest + "\n\nSETUP: " + plan["setup"] + "\nRUN: " + plan["run"] + "\n\nPREVIOUS FILES:\n" + ("\n\n".join(prior) or "(none)") + "\n\nGENERATE ONLY THIS FILE:\nPATH: " + target["path"] + "\nPURPOSE: " + target["purpose"] + "\nReturn the entire file and nothing else."},
    ]
    limit = 4096 if provider == "groq" else min(max(2500, config.ai_max_tokens // 2), 6000)
    raw, reason = _complete(provider, model, messages, limit, "project file generation")
    content = str(raw or "").strip()
    if reason == "length":
        retry = messages + [{"role": "assistant", "content": content[-2000:]}, {"role": "user", "content": "Regenerate this same file as a concise but complete implementation. Output raw file contents only."}]
        raw, reason = _complete(provider, model, retry, limit, "project file retry")
        content = str(raw or "").strip()
    if not content or reason == "length":
        raise ValueError("Could not complete " + target["path"] + " within the model output limit. No incomplete ZIP was delivered; reduce this module's scope or use a model with a larger output limit.")
    fence = chr(96) * 3
    if content.startswith(fence) and content.endswith(fence):
        content = re.sub(r"^" + re.escape(fence) + r"[^\n]*\n", "", content)
        content = re.sub(r"\n" + re.escape(fence) + r"$", "", content)
    data = content.encode("utf-8")
    if not content.strip() or len(data) > MAX_FILE_BYTES:
        raise ValueError(target["path"] + " is empty or too large. Split it into smaller modules.")
    return content.rstrip() + "\n"

def create_project_zip(plan, generated):
    missing = sorted({item["path"] for item in plan["files"]} - set(generated))
    if missing:
        raise ValueError("Project is missing required files: " + ", ".join(missing[:8]))
    unsafe = [path for path in generated if safe_project_path(path) != path]
    if unsafe:
        raise ValueError("Unsafe project path rejected: " + unsafe[0])
    if "README.md" not in generated:
        generated["README.md"] = _readme(plan, sorted(generated))
    root, archive, total = plan["project_name"], io.BytesIO(), 0
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in sorted(generated):
            if safe_project_path(path) != path:
                raise ValueError("Unsafe project path rejected: " + path)
            data = str(generated[path]).encode("utf-8")
            total += len(data)
            if total > MAX_PROJECT_BYTES:
                raise ValueError("Generated source exceeded the 4 MB project limit.")
            info = zipfile.ZipInfo(root + "/" + path)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            bundle.writestr(info, data)
    archive.seek(0)
    with zipfile.ZipFile(archive, "r") as check:
        names = check.namelist()
        if check.testzip() or len(names) != len(set(names)) or len(names) != len(generated):
            raise ValueError("The generated ZIP failed its integrity check.")
        if any(name.startswith("/") or ".." in name.split("/") for name in names):
            raise ValueError("The generated ZIP contains an unsafe path.")
    archive.seek(0)
    archive.name = root + ".zip"
    return archive

def build_project(prompt, on_progress=None):
    provider, model = get_current_provider(), get_model_for_provider()
    plan, generated = _plan(prompt, provider, model), {}
    total = len(plan["files"])
    for index, target in enumerate(plan["files"], 1):
        if on_progress:
            try:
                on_progress(index, total, target["path"])
            except Exception:
                log.debug("Project progress update failed", exc_info=True)
        if target["path"].lower() == "readme.md":
            generated[target["path"]] = _readme(plan, [item["path"] for item in plan["files"]])
        else:
            generated[target["path"]] = _file_contents(prompt, plan, target, generated, provider, model)
    return {"archive": create_project_zip(plan, generated), "project_name": plan["project_name"], "summary": plan["summary"], "file_count": len(generated), "files": sorted(generated)}

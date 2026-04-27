import os
import re
import time
import json
import requests
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
VAULT_PATH = Path(os.environ["OBSIDIAN_VAULT_PATH"]).expanduser()
ALLOWED_CHAT_ID = os.environ.get("ALLOWED_CHAT_ID", "").strip()

BASE_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
DUBAI_TZ = ZoneInfo("Asia/Dubai")

RAW_DIR = VAULT_PATH / "00_Inbox" / "raw" / "telegram"
DAILY_DIR = VAULT_PATH / "01_Daily"
AUDIO_DIR = VAULT_PATH / "04_Attachments" / "audio"
IMAGE_DIR = VAULT_PATH / "04_Attachments" / "images"
FILE_DIR = VAULT_PATH / "04_Attachments" / "files"

for directory in [RAW_DIR, DAILY_DIR, AUDIO_DIR, IMAGE_DIR, FILE_DIR]:
    directory.mkdir(parents=True, exist_ok=True)


def api(method: str, payload=None):
    response = requests.post(f"{BASE_URL}/{method}", json=payload or {}, timeout=30)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data)
    return data["result"]


def send_message(chat_id: int, text: str):
    api("sendMessage", {"chat_id": chat_id, "text": text})


def safe_slug(text: str, max_len: int = 60) -> str:
    text = text.strip().lower()
    text = re.sub(r"https?://", "", text)
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = text.strip("-")
    return text[:max_len] or "capture"


def telegram_file_path(file_id: str) -> str:
    result = api("getFile", {"file_id": file_id})
    return result["file_path"]


def download_telegram_file(file_id: str, dest: Path) -> Path:
    file_path = telegram_file_path(file_id)
    url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}"
    response = requests.get(url, timeout=60)
    response.raise_for_status()

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(response.content)
    return dest


def detect_message(message: dict):
    """
    Returns:
    medium, raw_text, attachment_relative_path
    """
    text = message.get("text") or message.get("caption") or ""

    if "voice" in message:
        file_id = message["voice"]["file_id"]
        return "voice", text, file_id, ".ogg", AUDIO_DIR

    if "audio" in message:
        file_id = message["audio"]["file_id"]
        ext = Path(message["audio"].get("file_name", "audio.mp3")).suffix or ".mp3"
        return "audio", text, file_id, ext, AUDIO_DIR

    if "photo" in message:
        # Telegram sends multiple sizes; use the largest.
        photo = message["photo"][-1]
        file_id = photo["file_id"]
        return "photo", text, file_id, ".jpg", IMAGE_DIR

    if "document" in message:
        doc = message["document"]
        file_id = doc["file_id"]
        ext = Path(doc.get("file_name", "file.bin")).suffix or ".bin"
        return "document", text, file_id, ext, FILE_DIR

    return "text", text, None, None, None


def create_capture_markdown(message: dict) -> Path:
    chat_id = message["chat"]["id"]

    if ALLOWED_CHAT_ID and str(chat_id) != ALLOWED_CHAT_ID:
        raise PermissionError(f"Ignoring unauthorized chat_id={chat_id}")

    msg_dt_utc = datetime.fromtimestamp(message["date"], tz=timezone.utc)
    msg_dt_local = msg_dt_utc.astimezone(DUBAI_TZ)

    medium, raw_text, file_id, ext, attachment_dir = detect_message(message)

    title_seed = raw_text.splitlines()[0] if raw_text else medium
    slug = safe_slug(title_seed)
    timestamp = msg_dt_local.strftime("%Y%m%d_%H%M%S")
    capture_id = f"cap_{timestamp}_{medium}"
    filename = f"{timestamp} - {medium} - {slug}.md"

    attachment_rel = ""
    if file_id:
        attachment_filename = f"{capture_id}{ext}"
        attachment_path = attachment_dir / attachment_filename
        download_telegram_file(file_id, attachment_path)
        attachment_rel = str(attachment_path.relative_to(VAULT_PATH))

    md_path = RAW_DIR / filename

    frontmatter = {
        "id": capture_id,
        "captured_at": msg_dt_local.isoformat(),
        "source": "telegram",
        "medium": medium,
        "telegram_chat_id": chat_id,
        "telegram_message_id": message.get("message_id"),
        "status": "raw",
        "privacy": "private",
        "attachment": attachment_rel,
        "tags": [],
    }

    body = [
        "---",
        *[f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in frontmatter.items()],
        "---",
        "",
        f"# {medium.title()} capture — {msg_dt_local.strftime('%Y-%m-%d %H:%M')}",
        "",
        "## Raw",
        raw_text.strip() if raw_text.strip() else "_No text yet._",
        "",
    ]

    if attachment_rel:
        body.extend([
            "## Attachment",
            f"[[{attachment_rel}]]",
            "",
        ])

    body.extend([
        "## Notes",
        "",
        "## Processing status",
        "- [ ] Reviewed",
        "- [ ] Summarized",
        "- [ ] Tagged",
        "- [ ] Linked to theme/project",
        "",
    ])

    md_path.write_text("\n".join(body), encoding="utf-8")
    append_to_daily_note(msg_dt_local, md_path, medium, raw_text)

    return md_path


def append_to_daily_note(msg_dt_local: datetime, capture_path: Path, medium: str, raw_text: str):
    daily_file = DAILY_DIR / f"{msg_dt_local.strftime('%Y-%m-%d')}.md"

    if not daily_file.exists():
        daily_file.write_text(
            f"# Daily Context — {msg_dt_local.strftime('%Y-%m-%d')}\n\n"
            "## Captures\n\n"
            "## What stood out today?\n\n"
            "## Open loops\n\n"
            "## Notes for weekly review\n\n",
            encoding="utf-8"
        )

    rel = capture_path.relative_to(VAULT_PATH)
    preview = raw_text.strip().splitlines()[0] if raw_text.strip() else medium
    preview = preview[:100]

    line = f"- {msg_dt_local.strftime('%H:%M')} — {medium} — [[{rel}]] — {preview}\n"

    content = daily_file.read_text(encoding="utf-8")
    marker = "## Captures\n\n"

    if marker in content:
        content = content.replace(marker, marker + line, 1)
    else:
        content += "\n## Captures\n\n" + line

    daily_file.write_text(content, encoding="utf-8")


def poll():
    offset = None

    print("Telegram ingestion started.")
    print("Send a message to your bot.")
    print("If ALLOWED_CHAT_ID is empty, the script will print incoming chat IDs.")

    while True:
        payload = {"timeout": 30}
        if offset is not None:
            payload["offset"] = offset

        try:
            updates = api("getUpdates", payload)
        except Exception as e:
            print(f"Polling error: {e}")
            time.sleep(5)
            continue

        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message")

            if not message:
                continue

            chat_id = message["chat"]["id"]

            if not ALLOWED_CHAT_ID:
                print(f"Incoming chat_id={chat_id}. Add this to .env as ALLOWED_CHAT_ID.")
                send_message(chat_id, f"Your chat_id is {chat_id}. Add it to ALLOWED_CHAT_ID.")
                continue

            try:
                md_path = create_capture_markdown(message)
                rel = md_path.relative_to(VAULT_PATH)
                send_message(chat_id, f"Saved ✅\n{rel}")
                print(f"Saved {rel}")
            except PermissionError as e:
                print(e)
            except Exception as e:
                print(f"Error: {e}")
                send_message(chat_id, f"Error saving capture: {e}")

        time.sleep(1)


if __name__ == "__main__":
    poll()
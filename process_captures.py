import os
import re
import json
import base64
import mimetypes
import shutil
import subprocess
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

# =============================================================================
# Configuration
# =============================================================================

VAULT_PATH = Path(os.environ["OBSIDIAN_VAULT_PATH"]).expanduser()

RAW_DIR = VAULT_PATH / "00_Inbox" / "raw" / "telegram"
PROCESSED_DIR = VAULT_PATH / "00_Inbox" / "processed"

PROCESSING_VERSION = "phase2_openrouter_openai_googlevision_handwriting_v2"

TIMEZONE = os.environ.get("TIMEZONE", "Asia/Dubai")
LOCAL_TZ = ZoneInfo(TIMEZONE)

MAX_TEXT_CHARS_FOR_LLM = int(os.environ.get("MAX_TEXT_CHARS_FOR_LLM", "16000"))
MAX_OCR_CHARS_FOR_IMAGE_REASONING = int(
    os.environ.get("MAX_OCR_CHARS_FOR_IMAGE_REASONING", "12000")
)

# -------------------------
# OpenRouter
# -------------------------

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OPENROUTER_BASE_URL = os.environ.get(
    "OPENROUTER_BASE_URL",
    "https://openrouter.ai/api/v1",
)
OPENROUTER_TEXT_MODEL = os.environ.get(
    "OPENROUTER_TEXT_MODEL",
    "google/gemini-2.5-flash",
)
OPENROUTER_VISION_MODEL = os.environ.get(
    "OPENROUTER_VISION_MODEL",
    "google/gemini-2.5-flash",
)
OPENROUTER_HANDWRITING_FALLBACK_MODEL = os.environ.get(
    "OPENROUTER_HANDWRITING_FALLBACK_MODEL",
    "openai/gpt-4o",
)
OPENROUTER_FALLBACK_MODEL = os.environ.get(
    "OPENROUTER_FALLBACK_MODEL",
    "openai/gpt-4o-mini",
)
OPENROUTER_SITE_URL = os.environ.get("OPENROUTER_SITE_URL", "http://localhost")
OPENROUTER_APP_NAME = os.environ.get(
    "OPENROUTER_APP_NAME",
    "Personal Context Engine Prototype",
)

openrouter_client = OpenAI(
    base_url=OPENROUTER_BASE_URL,
    api_key=OPENROUTER_API_KEY or "missing",
    default_headers={
        "HTTP-Referer": OPENROUTER_SITE_URL,
        "X-Title": OPENROUTER_APP_NAME,
    },
)

# -------------------------
# OpenAI transcription
# -------------------------

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_TRANSCRIBE_MODEL = os.environ.get(
    "OPENAI_TRANSCRIBE_MODEL",
    "gpt-4o-mini-transcribe",
)

openai_client = OpenAI(api_key=OPENAI_API_KEY or "missing")

# -------------------------
# Optional Google Cloud Vision via API key
# -------------------------

IMAGE_OCR_MODE = os.environ.get("IMAGE_OCR_MODE", "auto").lower()

GOOGLE_CLOUD_VISION_API_KEY = os.environ.get("GOOGLE_CLOUD_VISION_API_KEY", "")
GOOGLE_CLOUD_VISION_LANGUAGE_HINTS = [
    item.strip()
    for item in os.environ.get("GOOGLE_CLOUD_VISION_LANGUAGE_HINTS", "en,ar").split(",")
    if item.strip()
]

# =============================================================================
# Constants
# =============================================================================

PROCESSED_START = "<!-- PCE:PROCESSED:START -->"
PROCESSED_END = "<!-- PCE:PROCESSED:END -->"

AUDIO_EXTS = {
    ".ogg",
    ".oga",
    ".mp3",
    ".m4a",
    ".wav",
    ".webm",
    ".mp4",
    ".mpeg",
    ".mpga",
}

IMAGE_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".tiff",
    ".tif",
    ".gif",
    ".webp",
    ".heic",
    ".heif",
}

# =============================================================================
# General helpers
# =============================================================================

def now_iso() -> str:
    return datetime.now(LOCAL_TZ).isoformat()


def strip_json_fences(raw: str) -> str:
    raw = (raw or "").strip()
    raw = re.sub(r"^```json\s*", "", raw)
    raw = re.sub(r"^```\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()


def parse_json_or_fallback(raw: str, fallback_key: str = "raw_output") -> dict:
    cleaned = strip_json_fences(raw)
    try:
        return json.loads(cleaned)
    except Exception:
        return {
            fallback_key: raw,
            "parse_error": "Model did not return valid JSON.",
        }


def markdown_list(items) -> str:
    if not items:
        return "- _None detected._"
    return "\n".join(f"- {item}" for item in items)


def as_list(value) -> list:
    if not value:
        return []
    if isinstance(value, list):
        return value
    return [value]


def numeric_confidence(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def guess_mime_type(path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(path)
    return mime_type or "application/octet-stream"


def image_to_base64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("utf-8")


def image_to_data_url(path: Path) -> str:
    mime_type = guess_mime_type(path)
    encoded = image_to_base64(path)
    return f"data:{mime_type};base64,{encoded}"


def ensure_binary(name: str, install_hint: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(
            f"{name} not found in PATH. Install it with: {install_hint}. "
            f"Then restart your terminal and verify with: which {name}"
        )
    return path


# =============================================================================
# Markdown/frontmatter helpers
# =============================================================================

def parse_frontmatter(markdown: str) -> tuple[dict, str]:
    if not markdown.startswith("---"):
        return {}, markdown

    parts = markdown.split("---", 2)
    if len(parts) < 3:
        return {}, markdown

    raw_fm = parts[1].strip()
    body = parts[2].lstrip("\n")
    data = {}

    for line in raw_fm.splitlines():
        if ":" not in line:
            continue

        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()

        try:
            data[key] = json.loads(value)
        except Exception:
            data[key] = value.strip('"')

    return data, body


def render_frontmatter(data: dict) -> str:
    lines = ["---"]

    for key, value in data.items():
        lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")

    lines.append("---")
    return "\n".join(lines) + "\n\n"


def get_section(text: str, heading: str) -> str:
    pattern = rf"(^## {re.escape(heading)}\s*$)(.*?)(?=^## |\Z)"
    match = re.search(pattern, text, flags=re.MULTILINE | re.DOTALL)

    if not match:
        return ""

    return match.group(2).strip()


def remove_existing_processed_section(markdown: str) -> str:
    pattern = rf"\n?{re.escape(PROCESSED_START)}.*?{re.escape(PROCESSED_END)}\n?"
    return re.sub(pattern, "\n", markdown, flags=re.DOTALL).rstrip() + "\n"


def attachment_path(frontmatter: dict) -> Path | None:
    rel = frontmatter.get("attachment")

    if not rel:
        return None

    path = VAULT_PATH / rel
    return path if path.exists() else None


# =============================================================================
# OpenRouter helpers
# =============================================================================

def require_openrouter():
    if not OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY is not set.")


def openrouter_text_json(prompt: str, model: str | None = None) -> dict:
    require_openrouter()

    model = model or OPENROUTER_TEXT_MODEL

    response = openrouter_client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": prompt,
            }
        ],
        temperature=0,
    )

    raw = response.choices[0].message.content or ""
    parsed = parse_json_or_fallback(raw)

    if "parse_error" in parsed and model != OPENROUTER_FALLBACK_MODEL:
        response = openrouter_client.chat.completions.create(
            model=OPENROUTER_FALLBACK_MODEL,
            messages=[
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
            temperature=0,
        )

        raw = response.choices[0].message.content or ""
        parsed = parse_json_or_fallback(raw)

    return parsed


def openrouter_image_json(
    path: Path,
    prompt: str,
    model: str | None = None,
) -> dict:
    require_openrouter()

    model = model or OPENROUTER_VISION_MODEL
    data_url = image_to_data_url(path)

    response = openrouter_client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": prompt,
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": data_url,
                        },
                    },
                ],
            }
        ],
        temperature=0,
    )

    raw = response.choices[0].message.content or ""
    parsed = parse_json_or_fallback(raw)

    if "parse_error" in parsed and model != OPENROUTER_FALLBACK_MODEL:
        response = openrouter_client.chat.completions.create(
            model=OPENROUTER_FALLBACK_MODEL,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": prompt,
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": data_url,
                            },
                        },
                    ],
                }
            ],
            temperature=0,
        )

        raw = response.choices[0].message.content or ""
        parsed = parse_json_or_fallback(raw)

    return parsed


# =============================================================================
# Audio transcription
# =============================================================================

def convert_audio_if_needed(path: Path) -> Path:
    suffix = path.suffix.lower()

    if suffix in {".mp3", ".m4a", ".wav", ".webm", ".mp4", ".mpeg", ".mpga"}:
        return path

    if suffix not in {".ogg", ".oga"}:
        return path

    ensure_binary("ffmpeg", "brew install ffmpeg")

    converted = path.with_suffix(".mp3")

    if converted.exists() and converted.stat().st_size > 0:
        return converted

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(path),
        "-vn",
        "-ar",
        "44100",
        "-ac",
        "1",
        "-b:a",
        "96k",
        str(converted),
    ]

    subprocess.run(
        cmd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    return converted


def transcribe_audio(path: Path) -> str:
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not set. Audio transcription skipped.")

    audio_path = convert_audio_if_needed(path)

    with audio_path.open("rb") as audio_file:
        transcript = openai_client.audio.transcriptions.create(
            model=OPENAI_TRANSCRIBE_MODEL,
            file=audio_file,
            response_format="text",
        )

    if isinstance(transcript, str):
        return transcript.strip()

    return getattr(transcript, "text", str(transcript)).strip()


# =============================================================================
# Optional Google Cloud Vision OCR through API key
# =============================================================================

def google_cloud_vision_ocr(path: Path) -> dict:
    """
    Uses Google Cloud Vision REST API with an API key.
    No service account is required.

    Requires:
      GOOGLE_CLOUD_VISION_API_KEY=...
    """
    if not GOOGLE_CLOUD_VISION_API_KEY:
        return {
            "provider": "google_cloud_vision",
            "enabled": False,
            "text": "",
            "error": "GOOGLE_CLOUD_VISION_API_KEY not set.",
        }

    url = (
        "https://vision.googleapis.com/v1/images:annotate"
        f"?key={GOOGLE_CLOUD_VISION_API_KEY}"
    )

    payload = {
        "requests": [
            {
                "image": {
                    "content": image_to_base64(path),
                },
                "features": [
                    {
                        "type": "DOCUMENT_TEXT_DETECTION",
                    }
                ],
                "imageContext": {
                    "languageHints": GOOGLE_CLOUD_VISION_LANGUAGE_HINTS,
                },
            }
        ]
    }

    response = requests.post(url, json=payload, timeout=90)
    response.raise_for_status()

    data = response.json()
    result = data.get("responses", [{}])[0]

    if "error" in result:
        raise RuntimeError(result["error"].get("message", "Google Vision OCR failed."))

    full_text = result.get("fullTextAnnotation", {}).get("text", "") or ""

    pages_meta = []
    for page in result.get("fullTextAnnotation", {}).get("pages", []):
        pages_meta.append(
            {
                "width": page.get("width"),
                "height": page.get("height"),
                "confidence": page.get("confidence"),
                "block_count": len(page.get("blocks", [])),
            }
        )

    detected_languages = []
    for page in result.get("fullTextAnnotation", {}).get("pages", []):
        prop = page.get("property", {})
        for lang in prop.get("detectedLanguages", []):
            detected_languages.append(
                {
                    "languageCode": lang.get("languageCode"),
                    "confidence": lang.get("confidence"),
                }
            )

    return {
        "provider": "google_cloud_vision",
        "model": "DOCUMENT_TEXT_DETECTION",
        "enabled": True,
        "language_hints": GOOGLE_CLOUD_VISION_LANGUAGE_HINTS,
        "detected_languages": detected_languages,
        "text": full_text.strip(),
        "pages": pages_meta,
    }


# =============================================================================
# Image understanding
# =============================================================================

def classify_image_with_openrouter(path: Path) -> dict:
    prompt = """
You are routing one image for a personal context engine.

Classify the image so the system can decide how to process it.

Return STRICT JSON:
{
  "image_type": "handwritten_note|screenshot|catalog|receipt|form|printed_document|sign|photo|product_photo|whiteboard|table|menu|other",
  "layout_type": "single_item|multi_item_grid|table|form|freeform_text|mixed|unknown",
  "likely_languages": ["English", "Arabic"],
  "likely_scripts": ["Latin", "Arabic"],
  "contains_useful_text": true,
  "should_use_ocr": true,
  "reason": "short reason"
}

Rules:
- Use "handwritten_note" for notebook pages, handwritten planning, whiteboard-like notes, or journals.
- Use "catalog" for product lists, menus, flyers, price lists, or multi-item shopping/research pages.
- Use "screenshot" for app/browser/phone screenshots.
- Be conservative. Do not invent content.
""".strip()

    try:
        return openrouter_image_json(path, prompt)
    except Exception as e:
        return {
            "image_type": "unknown",
            "layout_type": "unknown",
            "likely_languages": [],
            "likely_scripts": [],
            "contains_useful_text": True,
            "should_use_ocr": True,
            "reason": f"OpenRouter classification failed: {e}",
        }


def openrouter_image_ocr_and_understanding(
    path: Path,
    google_ocr_result: dict | None = None,
    classification: dict | None = None,
) -> dict:
    google_ocr_result = google_ocr_result or {}
    classification = classification or {}

    google_text = google_ocr_result.get("text", "")
    ocr_provider = google_ocr_result.get("provider", "none")

    prompt = f"""
You are analyzing one image captured into a personal context engine.

Goal:
Convert this image into useful searchable personal context.

You may have OCR text from another OCR engine. Use it as evidence, but also inspect the image directly.

Tasks:
- Identify the image type.
- Detect visible languages/scripts.
- Extract visible text as accurately as possible.
- If the image is handwritten, produce a cleaned readable transcription and list uncertain words.
- If it is a catalog, menu, product page, receipt, table, or form, extract structured items/key-values/tables.
- Explain briefly why the user may have captured this image, but keep it as a possibility, not a fact.
- Suggest practical follow-up actions only when grounded in the image.
- Do not invent text, prices, products, or personal meaning.
- Mark uncertainty clearly.

Return STRICT JSON:
{{
  "image_type": "catalog|receipt|menu|screenshot|handwritten_note|printed_document|sign|product_photo|whiteboard|form|table|general_photo|other",
  "layout_type": "single_item|multi_item_grid|table|form|freeform_text|mixed|unknown",
  "likely_languages": [],
  "likely_scripts": [],
  "description": "",
  "visible_text": "",
  "cleaned_text": "",
  "uncertain_words_or_regions": [],
  "objects_or_visual_elements": [],
  "structured_items": [
    {{
      "name": "",
      "category": "",
      "brand": "",
      "description": "",
      "price": "",
      "currency": "",
      "quantity": "",
      "sku_or_code": "",
      "confidence": 0.0,
      "evidence": ""
    }}
  ],
  "key_values": [
    {{
      "key": "",
      "value": "",
      "confidence": 0.0,
      "evidence": ""
    }}
  ],
  "tables": [
    {{
      "title": "",
      "columns": [],
      "rows": []
    }}
  ],
  "personal_context_signals": [
    {{
      "signal": "",
      "why_it_may_matter": "",
      "confidence": 0.0
    }}
  ],
  "possible_actions": [],
  "uncertainties": [],
  "do_not_overinterpret": true
}}

Image classification hint:
{json.dumps(classification, ensure_ascii=False, indent=2)}

External OCR provider:
{ocr_provider}

External OCR text:
{google_text[:MAX_OCR_CHARS_FOR_IMAGE_REASONING]}
""".strip()

    return openrouter_image_json(path, prompt)


def combined_image_ocr_text(image_result: dict) -> str:
    vision = image_result.get("vision", {})
    parts = [
        image_result.get("ocr", {}).get("text", ""),
        vision.get("visible_text", ""),
        vision.get("cleaned_text", ""),
    ]

    deduped = []
    seen = set()
    for part in parts:
        normalized = (part or "").strip()
        if normalized and normalized not in seen:
            deduped.append(normalized)
            seen.add(normalized)

    return "\n\n".join(deduped)


def should_retry_handwriting_refinement(result: dict) -> bool:
    confidence = numeric_confidence(result.get("overall_confidence"))
    unreadable = as_list(result.get("unreadable_regions"))
    transcript = (result.get("cleaned_transcript", "") or "").strip()

    return confidence < 0.65 or bool(unreadable) or len(transcript) < 20


def refine_handwritten_transcript(path: Path, raw_ocr_text: str) -> dict:
    prompt = f"""
You are helping transcribe a handwritten note for a personal context engine.

You have:
1. The original image.
2. Raw OCR text that may contain errors.

Your job:
- Produce a cleaned transcript that is as close as possible to the actual handwritten content.
- Correct only obvious OCR mistakes.
- Preserve the writer's wording, structure, bullets, line breaks, and intent.
- Do not add ideas that are not visible in the image.
- Do not summarize in the cleaned transcript.
- If a word is uncertain, mark it with [?word] or [unclear].
- If multiple readings are possible, include the most likely reading and mention uncertainty.
- If a region is unreadable, mark it as [unreadable].
- Be conservative.

Return STRICT JSON:
{{
  "cleaned_transcript": "",
  "uncertain_words_or_phrases": [
    {{
      "text": "",
      "possible_alternatives": [],
      "confidence": 0.0,
      "reason": ""
    }}
  ],
  "unreadable_regions": [],
  "corrections_made": [
    {{
      "from": "",
      "to": "",
      "reason": ""
    }}
  ],
  "overall_confidence": 0.0,
  "notes": ""
}}

Raw OCR text:
{raw_ocr_text[:MAX_OCR_CHARS_FOR_IMAGE_REASONING]}
""".strip()

    primary_model = OPENROUTER_VISION_MODEL
    result = openrouter_image_json(
        path=path,
        prompt=prompt,
        model=primary_model,
    )
    result["handwriting_refinement_model"] = primary_model
    result["fallback_used"] = False

    if (
        should_retry_handwriting_refinement(result)
        and OPENROUTER_HANDWRITING_FALLBACK_MODEL
        and OPENROUTER_HANDWRITING_FALLBACK_MODEL != primary_model
    ):
        stronger = openrouter_image_json(
            path=path,
            prompt=prompt,
            model=OPENROUTER_HANDWRITING_FALLBACK_MODEL,
        )
        stronger["handwriting_refinement_model"] = (
            OPENROUTER_HANDWRITING_FALLBACK_MODEL
        )
        stronger["fallback_used"] = True
        stronger["primary_result"] = result
        return stronger

    return result


def format_handwriting_refinement(result: dict) -> str:
    cleaned = (result.get("cleaned_transcript", "") or "").strip()
    uncertain = as_list(result.get("uncertain_words_or_phrases"))
    unreadable = as_list(result.get("unreadable_regions"))
    corrections = as_list(result.get("corrections_made"))

    sections = [
        "Refined handwritten transcript:\n"
        + (cleaned or "_No refined transcript returned._")
    ]

    if uncertain:
        lines = []
        for item in uncertain:
            if isinstance(item, dict):
                text = item.get("text", "")
                confidence = item.get("confidence", "")
                reason = item.get("reason", "")
                alternatives = item.get("possible_alternatives", []) or []
                suffix = []
                if confidence != "":
                    suffix.append(f"confidence {confidence}")
                if alternatives:
                    suffix.append("alternatives: " + ", ".join(map(str, alternatives)))
                if reason:
                    suffix.append(str(reason))
                detail = f" - {'; '.join(suffix)}" if suffix else ""
                lines.append(f"- {text}{detail}")
            else:
                lines.append(f"- {item}")
        sections.append("Uncertain words or phrases:\n" + "\n".join(lines))

    if unreadable:
        sections.append("Unreadable regions:\n" + markdown_list(unreadable))

    if corrections:
        lines = []
        for item in corrections:
            if isinstance(item, dict):
                source = item.get("from", "")
                target = item.get("to", "")
                reason = item.get("reason", "")
                line = f"- {source} -> {target}"
                if reason:
                    line += f" - {reason}"
                lines.append(line)
            else:
                lines.append(f"- {item}")
        sections.append("Corrections made:\n" + "\n".join(lines))

    sections.append(
        "Handwriting refinement metadata:\n"
        f"- Overall confidence: {result.get('overall_confidence', 'unknown')}\n"
        f"- Model: {result.get('handwriting_refinement_model', 'unknown')}\n"
        f"- Fallback used: {result.get('fallback_used', False)}\n"
        f"- Notes: {result.get('notes', '')}"
    )

    return "\n\n".join(sections)


def process_image(path: Path) -> dict:
    """
    Image processing strategy:

    IMAGE_OCR_MODE=openrouter:
      OpenRouter does OCR-like extraction + image understanding.

    IMAGE_OCR_MODE=google_vision:
      Google Cloud Vision API-key OCR first, then OpenRouter understanding.

    IMAGE_OCR_MODE=auto:
      Use Google Vision if GOOGLE_CLOUD_VISION_API_KEY exists,
      otherwise OpenRouter only.

    IMAGE_OCR_MODE=none:
      Skip image processing.
    """
    if IMAGE_OCR_MODE == "none":
        return {
            "mode": "none",
            "classification": {},
            "ocr": {
                "provider": "none",
                "text": "",
            },
            "vision": {},
        }

    classification = classify_image_with_openrouter(path)

    google_ocr_result = {
        "provider": "none",
        "text": "",
    }

    use_google = False

    if IMAGE_OCR_MODE == "google_vision":
        use_google = True
    elif IMAGE_OCR_MODE == "auto" and GOOGLE_CLOUD_VISION_API_KEY:
        use_google = bool(classification.get("should_use_ocr", True))
    elif IMAGE_OCR_MODE == "openrouter":
        use_google = False

    if use_google:
        try:
            google_ocr_result = google_cloud_vision_ocr(path)
        except Exception as e:
            google_ocr_result = {
                "provider": "google_cloud_vision",
                "text": "",
                "error": str(e),
            }

    vision_result = openrouter_image_ocr_and_understanding(
        path=path,
        google_ocr_result=google_ocr_result,
        classification=classification,
    )

    return {
        "mode": IMAGE_OCR_MODE,
        "classification": classification,
        "ocr": google_ocr_result,
        "vision": vision_result,
    }


# =============================================================================
# Text enrichment
# =============================================================================

def summarize_and_extract(clean_text: str, frontmatter: dict) -> dict:
    if not clean_text.strip():
        return {
            "summary": "",
            "topics": [],
            "entities": [],
            "open_loops": [],
            "possible_actions": [],
            "reflection_prompts": [],
            "sensitivity": "unknown",
            "notes": "No clean text available.",
        }

    prompt = f"""
You are processing one capture for a personal context engine.

The product helps the user organize personal notes, links, voice notes,
screenshots, photos, and reflections into useful context.

Be grounded and conservative.
Do not diagnose, therapize, or make strong identity claims.
Do not invent details.
Surface patterns as possibilities, not conclusions.

Return STRICT JSON with this shape:
{{
  "summary": "1-3 sentence practical summary",
  "topics": ["short topic"],
  "entities": ["people, products, concepts, places, companies mentioned"],
  "open_loops": ["unresolved question or thread"],
  "possible_actions": ["small concrete next action, if any"],
  "reflection_prompts": ["gentle reflection prompt, if useful"],
  "sensitivity": "low|medium|high",
  "notes": "brief note about uncertainty or ambiguity"
}}

Capture metadata:
- source: {frontmatter.get("source")}
- medium: {frontmatter.get("medium")}
- captured_at: {frontmatter.get("captured_at")}

Capture text:
{clean_text[:MAX_TEXT_CHARS_FOR_LLM]}
""".strip()

    try:
        ai = openrouter_text_json(prompt)
    except Exception as e:
        return {
            "summary": "",
            "topics": [],
            "entities": [],
            "open_loops": [],
            "possible_actions": [],
            "reflection_prompts": [],
            "sensitivity": "unknown",
            "notes": f"OpenRouter enrichment failed: {e}",
        }

    return {
        "summary": ai.get("summary", ""),
        "topics": ai.get("topics", []),
        "entities": ai.get("entities", []),
        "open_loops": ai.get("open_loops", []),
        "possible_actions": ai.get("possible_actions", []),
        "reflection_prompts": ai.get("reflection_prompts", []),
        "sensitivity": ai.get("sensitivity", "unknown"),
        "notes": ai.get("notes", ai.get("parse_error", "")),
    }


# =============================================================================
# Processed Markdown rendering
# =============================================================================

def build_processed_section(
    clean_text: str,
    ai: dict,
    extraction_sources: list[str],
) -> str:
    return f"""
{PROCESSED_START}

## Processed Context

### Clean text

{clean_text.strip() or "_No clean text available._"}

### AI summary

{ai.get("summary") or "_No summary generated._"}

### Topics

{markdown_list(ai.get("topics", []))}

### Entities / concepts

{markdown_list(ai.get("entities", []))}

### Open loops

{markdown_list(ai.get("open_loops", []))}

### Possible actions

{markdown_list(ai.get("possible_actions", []))}

### Reflection prompts

{markdown_list(ai.get("reflection_prompts", []))}

### Processing metadata

- Processed at: {now_iso()}
- Processing version: {PROCESSING_VERSION}
- Extraction sources: {", ".join(extraction_sources) or "none"}
- Text model: {OPENROUTER_TEXT_MODEL}
- Vision model: {OPENROUTER_VISION_MODEL}
- Handwriting fallback model: {OPENROUTER_HANDWRITING_FALLBACK_MODEL}
- Fallback model: {OPENROUTER_FALLBACK_MODEL}
- Transcription model: {OPENAI_TRANSCRIBE_MODEL}
- Image OCR mode: {IMAGE_OCR_MODE}
- Google Vision enabled: {bool(GOOGLE_CLOUD_VISION_API_KEY)}
- Sensitivity estimate: {ai.get("sensitivity", "unknown")}
- Notes: {ai.get("notes", "")}

{PROCESSED_END}
""".strip() + "\n"


# =============================================================================
# Main capture processing
# =============================================================================

def process_capture(md_path: Path, force: bool = False):
    original = md_path.read_text(encoding="utf-8")
    frontmatter, body = parse_frontmatter(original)

    if frontmatter.get("status") == "processed" and not force:
        print(f"Skipping already processed: {md_path.name}")
        return

    if "#noai" in original.lower() or "#private" in original.lower():
        frontmatter["status"] = "private_unprocessed"
        frontmatter["processed_at"] = now_iso()
        frontmatter["processing_version"] = PROCESSING_VERSION
        updated = render_frontmatter(frontmatter) + body
        md_path.write_text(updated, encoding="utf-8")
        print(f"Skipped private/no-AI capture: {md_path.name}")
        return

    medium = str(frontmatter.get("medium", "text")).lower()
    raw_text = get_section(body, "Raw")
    att_path = attachment_path(frontmatter)

    clean_parts = []
    extraction_sources = []

    if raw_text and raw_text != "_No text yet._":
        clean_parts.append("Raw text:\n" + raw_text.strip())
        extraction_sources.append("raw_text")

    if att_path:
        suffix = att_path.suffix.lower()

        if suffix in AUDIO_EXTS or medium in {"voice", "audio"}:
            print(f"Transcribing: {att_path.name}")

            try:
                transcript = transcribe_audio(att_path)
                if transcript:
                    clean_parts.append("Audio transcript:\n" + transcript)
                    extraction_sources.append("audio_transcription:openai")
                    frontmatter["has_transcript"] = True
            except Exception as e:
                print(f"Transcription skipped for {att_path.name}: {e}")
                clean_parts.append(f"Audio transcription failed: {e}")
                extraction_sources.append("audio_transcription_failed")
                frontmatter["has_transcript"] = False

        elif suffix in IMAGE_EXTS or medium in {"photo", "image", "screenshot"}:
            print(f"Image processing: {att_path.name}")

            try:
                image_result = process_image(att_path)

                ocr_text = image_result.get("ocr", {}).get("text", "")
                vision = image_result.get("vision", {})
                visible_text = vision.get("visible_text", "")
                cleaned_text = vision.get("cleaned_text", "")
                classification = image_result.get("classification", {})
                image_type = vision.get(
                    "image_type",
                    classification.get("image_type", "unknown"),
                )

                if ocr_text:
                    clean_parts.append("Google Vision OCR text:\n" + ocr_text)
                    extraction_sources.append("image_ocr:google_cloud_vision")

                if visible_text and visible_text != ocr_text:
                    clean_parts.append("OpenRouter visible text:\n" + visible_text)
                    extraction_sources.append("image_text:openrouter")

                if cleaned_text and cleaned_text not in {ocr_text, visible_text}:
                    clean_parts.append("OpenRouter cleaned text:\n" + cleaned_text)
                    extraction_sources.append("image_cleaned_text:openrouter")

                if image_type == "handwritten_note":
                    combined_ocr_text = combined_image_ocr_text(image_result)
                    print(f"Refining handwritten OCR: {att_path.name}")
                    handwriting_result = refine_handwritten_transcript(
                        path=att_path,
                        raw_ocr_text=combined_ocr_text,
                    )
                    clean_parts.append(
                        format_handwriting_refinement(handwriting_result)
                    )
                    clean_parts.append(
                        "Handwriting refinement JSON:\n"
                        + json.dumps(
                            handwriting_result,
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    extraction_sources.append("handwriting_refinement:openrouter")
                    frontmatter["handwriting_refined"] = True
                    frontmatter["handwriting_confidence"] = handwriting_result.get(
                        "overall_confidence"
                    )
                    frontmatter["handwriting_refinement_model"] = (
                        handwriting_result.get("handwriting_refinement_model")
                    )
                    frontmatter["handwriting_fallback_used"] = (
                        handwriting_result.get("fallback_used", False)
                    )
                else:
                    frontmatter["handwriting_refined"] = False

                clean_parts.append(
                    "Image understanding JSON:\n"
                    + json.dumps(image_result, ensure_ascii=False, indent=2)
                )
                extraction_sources.append("image_understanding:openrouter")

                frontmatter["image_type"] = image_type
                frontmatter["layout_type"] = vision.get(
                    "layout_type",
                    classification.get("layout_type", "unknown"),
                )
                frontmatter["likely_languages"] = vision.get(
                    "likely_languages",
                    classification.get("likely_languages", []),
                )
                frontmatter["likely_scripts"] = vision.get(
                    "likely_scripts",
                    classification.get("likely_scripts", []),
                )
                frontmatter["ocr_provider"] = image_result.get("ocr", {}).get(
                    "provider",
                    "none",
                )
                frontmatter["has_structured_items"] = bool(
                    vision.get("structured_items")
                )
                frontmatter["has_image_understanding"] = True

            except Exception as e:
                print(f"Image processing skipped for {att_path.name}: {e}")
                clean_parts.append(f"Image processing failed: {e}")
                extraction_sources.append("image_processing_failed")
                frontmatter["has_image_understanding"] = False

        else:
            clean_parts.append(f"Attachment exists but was not processed: {att_path}")
            extraction_sources.append("attachment_unprocessed")

    clean_text = "\n\n".join(part.strip() for part in clean_parts if part.strip())

    print(f"AI enrichment: {md_path.name}")
    ai = summarize_and_extract(clean_text, frontmatter)

    frontmatter["status"] = "processed"
    frontmatter["processed_at"] = now_iso()
    frontmatter["processing_version"] = PROCESSING_VERSION
    frontmatter["topics"] = ai.get("topics", [])
    frontmatter["entities"] = ai.get("entities", [])
    frontmatter["open_loops"] = ai.get("open_loops", [])
    frontmatter["possible_actions"] = ai.get("possible_actions", [])
    frontmatter["sensitivity"] = ai.get("sensitivity", "unknown")

    body_without_processed = remove_existing_processed_section(body)
    processed_section = build_processed_section(
        clean_text=clean_text,
        ai=ai,
        extraction_sources=extraction_sources,
    )

    updated = render_frontmatter(frontmatter) + body_without_processed + "\n" + processed_section
    md_path.write_text(updated, encoding="utf-8")

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    print(f"Processed ✅ {md_path.name}")


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--force",
        action="store_true",
        help="Reprocess already processed captures.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Max files to process.",
    )
    parser.add_argument(
        "--file",
        type=str,
        default="",
        help="Process one specific Markdown file path.",
    )

    args = parser.parse_args()

    if args.file:
        path = Path(args.file).expanduser()

        if not path.is_absolute():
            path = Path.cwd() / path

        process_capture(path, force=args.force)
        print("Done. Processed 1 capture.")
        return

    files = sorted(RAW_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime)

    count = 0

    for md_path in files:
        if count >= args.limit:
            break

        try:
            text = md_path.read_text(encoding="utf-8")
            fm, _ = parse_frontmatter(text)

            if fm.get("status") == "processed" and not args.force:
                continue

            process_capture(md_path, force=args.force)
            count += 1

        except Exception as e:
            print(f"Failed ❌ {md_path.name}: {e}")

    print(f"Done. Processed {count} capture(s).")


if __name__ == "__main__":
    main()

Yes — and for handwritten notes, you **should** use an LLM pass. But it should be designed as a **correction + uncertainty layer**, not as a rewrite layer.

The right pipeline is:

```text
image
→ OCR / vision transcription
→ LLM readability pass using original image + OCR text
→ cleaned transcript
→ uncertain words / low-confidence regions
→ summary / tags / actions
```

This fits the product direction well: the goal is not just extracting raw text, but turning captured material into trustworthy personal context. Your S1 framing says the product wins when scattered captures become usable context, not merely when capture gets easier. 

## Recommended handwritten-note pipeline

Use **two passes**:

```text
Pass 1 — transcription/extraction
OpenRouter vision model or Google Vision OCR produces raw text.

Pass 2 — correction/readability
LLM sees:
  - original image
  - raw OCR text
  - instruction to preserve meaning
  - instruction to mark uncertainty
```

The second pass should produce structured output like:

```json
{
  "raw_ocr_text": "...",
  "cleaned_transcript": "...",
  "uncertain_words": [
    {
      "text": "possibly 'workflow'",
      "reason": "word is partially obscured",
      "confidence": 0.62
    }
  ],
  "corrections_made": [
    {
      "from": "contxt engin",
      "to": "context engine",
      "reason": "clear from surrounding phrase"
    }
  ],
  "unreadable_regions": [
    "bottom-right line"
  ],
  "confidence": 0.78
}
```

## Important rule

Do **not** ask the LLM to “improve” the note freely.

That risks hallucination. Ask it to:

```text
clean up obvious OCR errors
preserve original wording
keep uncertain words marked
avoid adding missing ideas
avoid summarizing during the transcript pass
```

Then run a separate summary/extraction pass after you have a cleaned transcript.

## Best prompt for handwritten OCR correction

Use this prompt for the image + OCR pass:

```text
You are helping transcribe a handwritten note for a personal context engine.

You have:
1. The original image.
2. Raw OCR text that may contain errors.

Your job:
- Produce a cleaned transcript that is as close as possible to the actual handwritten content.
- Correct only obvious OCR mistakes.
- Preserve the writer’s wording, structure, bullets, line breaks, and intent.
- Do not add ideas that are not visible in the image.
- Do not summarize in the cleaned transcript.
- If a word is uncertain, mark it with [?word] or [unclear].
- If multiple readings are possible, include the most likely reading and mention uncertainty.
- If a region is unreadable, mark it as [unreadable].
- Be conservative.

Return STRICT JSON:
{
  "cleaned_transcript": "",
  "uncertain_words_or_phrases": [
    {
      "text": "",
      "possible_alternatives": [],
      "confidence": 0.0,
      "reason": ""
    }
  ],
  "unreadable_regions": [],
  "corrections_made": [
    {
      "from": "",
      "to": "",
      "reason": ""
    }
  ],
  "overall_confidence": 0.0,
  "notes": ""
}

Raw OCR text:
{{raw_ocr_text}}
```

## How to integrate into your current code

In your current image pipeline, add a dedicated handwriting cleanup function after `process_image()`.

Conceptually:

```python
image_result = process_image(att_path)

if image_result["vision"]["image_type"] == "handwritten_note":
    handwriting_result = refine_handwritten_transcript(
        image_path=att_path,
        raw_ocr_text=combined_ocr_text,
    )
```

Then store both:

```markdown
### Raw OCR text

...

### Cleaned handwritten transcript

...

### Uncertain words

...

### Corrections made

...
```

## Add this function

```python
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
{raw_ocr_text[:12000]}
""".strip()

    return openrouter_image_json(
        path=path,
        prompt=prompt,
        model=OPENROUTER_VISION_MODEL,
    )
```

## Update the image branch

After this part:

```python
image_result = process_image(att_path)
```

add:

```python
vision = image_result.get("vision", {})
classification = image_result.get("classification", {})

image_type = vision.get(
    "image_type",
    classification.get("image_type", "unknown"),
)

combined_ocr_text = "\n\n".join(
    part for part in [
        image_result.get("ocr", {}).get("text", ""),
        vision.get("visible_text", ""),
        vision.get("cleaned_text", ""),
    ]
    if part
)

if image_type == "handwritten_note":
    handwriting_result = refine_handwritten_transcript(
        path=att_path,
        raw_ocr_text=combined_ocr_text,
    )

    clean_parts.append(
        "Handwritten note refined transcript JSON:\n"
        + json.dumps(handwriting_result, ensure_ascii=False, indent=2)
    )

    refined_text = handwriting_result.get("cleaned_transcript", "")
    if refined_text:
        clean_parts.append("Refined handwritten transcript:\n" + refined_text)

    extraction_sources.append("handwriting_refinement:openrouter")
    frontmatter["handwriting_refined"] = True
    frontmatter["handwriting_confidence"] = handwriting_result.get(
        "overall_confidence",
        None,
    )
```

## Recommended model strategy

For handwritten notes, I would use:

```text
Primary:
  OpenRouter vision model with strong image reasoning

Good candidates:
  google/gemini-2.5-flash
  openai/gpt-4o-mini
  openai/gpt-4o

Cost-saving approach:
  Gemini 2.5 Flash for first pass
  GPT-4o only as fallback for low-confidence handwriting
```

For the fallback trigger:

```text
if overall_confidence < 0.65
or unreadable_regions is not empty
or cleaned transcript is too short
→ retry with stronger model
```

## Add a stronger-model fallback

Add this env var:

```bash
OPENROUTER_HANDWRITING_FALLBACK_MODEL=openai/gpt-4o
```

Then:

```python
OPENROUTER_HANDWRITING_FALLBACK_MODEL = os.environ.get(
    "OPENROUTER_HANDWRITING_FALLBACK_MODEL",
    "openai/gpt-4o",
)
```

And modify the refinement function:

```python
def refine_handwritten_transcript(path: Path, raw_ocr_text: str) -> dict:
    prompt = f"""... same prompt ..."""

    result = openrouter_image_json(
        path=path,
        prompt=prompt,
        model=OPENROUTER_VISION_MODEL,
    )

    confidence = result.get("overall_confidence", 0) or 0
    unreadable = result.get("unreadable_regions", [])

    if confidence < 0.65 or unreadable:
        stronger = openrouter_image_json(
            path=path,
            prompt=prompt,
            model=OPENROUTER_HANDWRITING_FALLBACK_MODEL,
        )
        stronger["fallback_used"] = OPENROUTER_HANDWRITING_FALLBACK_MODEL
        return stronger

    return result
```

## What not to do

Avoid this:

```text
“Rewrite this note clearly.”
“Improve this handwritten note.”
“Make this more readable.”
“Fill in missing words from context.”
```

Those prompts are too permissive. They will make the output nicer but less faithful.

Use:

```text
“Produce a cleaned transcript as close as possible to the actual handwriting.”
“Correct only obvious OCR errors.”
“Mark uncertainty.”
“Do not add missing ideas.”
```

## Best output structure in Obsidian

For handwritten notes, the processed section should contain:

```markdown
### Raw OCR / vision text

...

### Refined handwritten transcript

...

### Uncertain words or phrases

- [?workflow] — confidence 0.62
- [unclear] bottom-right line

### Corrections made

- “contxt” → “context”
- “engin” → “engine”

### AI summary

...

### Topics

...

### Open loops

...
```

## Final recommendation

Yes: add an LLM pass, but make it a **faithfulness-preserving transcription refinement pass**.

The best architecture is:

```text
OCR/vision extracts rough text
→ LLM compares image + rough OCR
→ cleaned transcript with uncertainty
→ separate summarization/context pass
```

This gives you better readability while protecting against hallucinated “improvements.”

"""LLM script translator & normalizer using Gemini 2.5 Flash.

Translates scripts idiomatically into target Indian languages (never transliterates),
preserves approved English technical terms, and expands numbers into spoken words.
"""

import json
import os
import re
import time
import urllib.request
from dotenv import load_dotenv
from google import genai

import pipeline

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LANG_INSTRUCTIONS = {
    "te": ("Telugu", "తెలుగు", "Telugu Unicode script", (0x0C00, 0x0C7F)),
    "hi": ("Hindi", "हिन्दी", "Devanagari script", (0x0900, 0x097F)),
    "ta": ("Tamil", "தமிழ்", "Tamil Unicode script", (0x0B80, 0x0BFF)),
    "kn": ("Kannada", "ಕನ್ನಡ", "Kannada Unicode script", (0x0C80, 0x0CFF)),
    "gu": ("Gujarati", "ગુજરાતી", "Gujarati Unicode script", (0x0A80, 0x0AFF)),
    "ml": ("Malayalam", "മലയാളം", "Malayalam Unicode script", (0x0D00, 0x0D7F)),
    "mr": ("Marathi", "मराठी", "Devanagari script", (0x0900, 0x097F)),
    "bn": ("Bengali", "বাংলা", "Bengali Unicode script", (0x0980, 0x09FF)),
}


def _has_foreign_indic_chars(text: str, target_lang_key: str) -> bool:
    """Detect if Telugu (or another non-target Indic script) leaked into translated output."""
    if target_lang_key == "te":
        return False
    # Check for Telugu Unicode block (U+0C00..U+0C7F)
    return any(0x0C00 <= ord(ch) <= 0x0C7F for ch in text)


def _call_sarvam_llm(prompt: str, sarvam_key: str) -> str:
    """Fallback translation via Sarvam-105B (works in all Render server regions)."""
    req = urllib.request.Request(
        "https://api.sarvam.ai/v1/chat/completions",
        data=json.dumps(
            {
                "model": "sarvam-105b",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "reasoning_effort": "low",
                "max_tokens": 16384,
            }
        ).encode("utf-8"),
        headers={"Authorization": f"Bearer {sarvam_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        content = (data["choices"][0]["message"].get("content") or "").strip()
        if not content:
            raise RuntimeError("Sarvam-105B returned empty content")
        return content


def convert_episode_with_gemini(
    episode_num: int,
    episode_body: str,
    target_lang_key: str,
    custom_instructions: str = "",
    api_key: str | None = None,
) -> str:
    """Translate/adapt one episode into natural, idiomatic target-language Markdown."""
    load_dotenv(os.path.join(BASE_DIR, ".env"))
    key = api_key or os.environ.get("GEMINI_API_KEY", "")
    sarvam_key = os.environ.get("SARVAM_API_KEY", "")
    if not key and not sarvam_key:
        raise RuntimeError("Missing GEMINI_API_KEY and SARVAM_API_KEY in .env")

    lang_name, native_name, script_desc, _ = LANG_INSTRUCTIONS[target_lang_key]
    client = genai.Client(api_key=key) if key else None

    extra_rule = f"\n6. CLIENT INSTRUCTIONS: {custom_instructions.strip()}" if custom_instructions.strip() else ""
    prompt = f"""You are a native {lang_name} ({native_name}) broadcast scriptwriter for voiceovers.

TASK:
If the source is in Telugu or Romanized Telugu, **TRANSLATE the full meaning into natural, fluent, everyday spoken {lang_name}** ({script_desc}).
If the source is already in {lang_name}, clean it into {script_desc} without changing its meaning.

CRITICAL RULES (MUST FOLLOW):
1. **TRANSLATE MEANING — NEVER TRANSLITERATE.** Do NOT write Telugu words like "నమస్కారం / మీ / లో / ఉంటే / జరుగుతున్న / దగ్గర / అవుతున్నాయి" using {lang_name} letters. Use genuine, natural {lang_name} grammar and vocabulary (e.g., in Hindi: "नमस्ते। अगर आपके वॉलेट में हेल्थ इंश्योरेंस कार्ड है...").
2. **ZERO SOURCE SCRIPT LEAK:** Output MUST contain ZERO Telugu characters (if target is not Telugu).
3. Keep standard English technical terms in English (Health insurance, IRDAI, Pre-Auth, Cashless, Hospital, Policy, OTP, APK, WhatsApp, UPI, UIDAI, Section 13, Form 4A, Cyber Crime) for natural code-switching.
4. **SPOKEN NUMBERS FOR TTS:** Convert ALL digits, percentages, and episode numbers into spoken {lang_name} words (e.g., "100%" -> spoken {lang_name} words for "hundred percent"; "5" -> spoken {lang_name} word for "five").
5. Output ONLY clean Markdown in this exact format (no extra commentary):

### Episode {episode_num}: <Translated Title>

(0:00-0:45) Hook: "<spoken {lang_name} text>"

(0:45-1:30) Core Point 1: "<spoken {lang_name} text>"

(1:30-2:30) Core Point 2: "<spoken {lang_name} text>"

(2:30-3:00) Action CTA: "<spoken {lang_name} text>"{extra_rule}

SOURCE EPISODE:
{episode_body}
"""
    text = ""
    for attempt in range(3):
        raw_out = ""
        if client is not None:
            try:
                resp = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
                raw_out = (resp.text or "").strip()
            except Exception as exc:
                err_s = str(exc)
                if ("FAILED_PRECONDITION" in err_s or "location" in err_s.lower()) and sarvam_key:
                    raw_out = _call_sarvam_llm(prompt, sarvam_key)
                elif "503" in err_s and attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    continue
                elif sarvam_key:
                    raw_out = _call_sarvam_llm(prompt, sarvam_key)
                else:
                    raise
        else:
            raw_out = _call_sarvam_llm(prompt, sarvam_key)

        text = re.sub(r"^```(?:markdown|md)?\s*", "", raw_out)
        text = re.sub(r"\s*```$", "", text).strip()
        if not _has_foreign_indic_chars(text, target_lang_key) or attempt == 2:
            return text
        prompt += "\n\nIMPORTANT RETRY: Your previous output still contained Telugu script characters. Translate 100% of Telugu words into pure " + lang_name + "!"
    return text
    return text


def prepare_script_file(
    source_path: str,
    target_lang_key: str,
    out_path: str,
    episode_filter: str = "1",
    custom_instructions: str = "",
) -> str:
    """Read .docx/.md, translate requested episodes to target_lang_key, and save .md."""
    raw_text = pipeline.read_script_file(source_path)
    episodes = pipeline.extract_episodes(raw_text, episode_filter)
    converted_blocks: list[str] = [
        f"# PLEXAR SUTRA — {LANG_INSTRUCTIONS[target_lang_key][0].upper()} MASTER SCRIPT\n"
    ]
    for ep_num, ep_body in episodes:
        print(f"[PREP] Translating Episode {ep_num} -> {target_lang_key}...", flush=True)
        converted_blocks.append(
            convert_episode_with_gemini(
                ep_num, ep_body, target_lang_key, custom_instructions=custom_instructions
            )
        )

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    final_md = "\n\n---\n\n".join(converted_blocks) + "\n"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(final_md)
    return out_path

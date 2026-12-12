"""Optional cloud perception: Indic speech (Sarvam) and scale-display reading (Claude vision).

Both are optional. Without keys the app falls back to typed entry, and every value,
however it was captured, is read back and confirmed before it is recorded.
"""
from __future__ import annotations

import base64
import json
import os
import re

import httpx

SARVAM_URL = "https://api.sarvam.ai/speech-to-text"
LANG_CODES = {"hi": "hi-IN", "kn": "kn-IN", "en": "en-IN", "ta": "ta-IN", "te": "te-IN", "bn": "bn-IN",
              "mr": "mr-IN", "gu": "gu-IN", "ml": "ml-IN"}
VISION_MODEL = os.environ.get("SONASETU_MODEL", "claude-opus-5-5")


def speech_available() -> bool:
    return bool(os.environ.get("SARVAM_API_KEY"))


def transcribe(audio: bytes, filename: str, lang: str = "hi") -> dict:
    key = os.environ.get("SARVAM_API_KEY")
    if not key:
        return {"ok": False, "error": "Voice needs a Sarvam API key; type the weight instead."}
    files = {"file": (filename, audio)}
    data = {"model": "saaras:v4", "mode": "transcribe", "language_code": LANG_CODES.get(lang, "unknown")}
    r = httpx.post(SARVAM_URL, headers={"api-subscription-key": key}, files=files, data=data, timeout=40)
    if r.status_code != 200:
        return {"ok": False, "error": f"speech service returned {r.status_code}"}
    j = r.json()
    return {"ok": True, "transcript": j.get("transcript", ""), "language": j.get("language_code")}


def _client():
    try:
        import anthropic
    except ImportError:
        return None
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return None
    return anthropic.Anthropic()


def vision_available() -> bool:
    return _client() is not None


def read_scale_photo(image: bytes, media_type: str = "image/jpeg") -> dict:
    """Read a weighing scale's display. The person must still confirm the value."""
    client = _client()
    if client is None:
        return {"ok": False, "error": "Photo reading needs an Anthropic API key; type the reading instead."}
    import anthropic
    prompt = ("This is a photo of a jewellery weighing scale display. Read exactly the digits shown on the display. "
              "Reply with JSON only: {\"reading\": \"<digits with decimal point exactly as shown>\", "
              "\"unit\": \"g|mg|ct|other\", \"stable\": true|false, \"legible\": true|false}. "
              "If any digit is unclear, set legible to false. Do not guess.")
    try:
        msg = client.messages.create(
            model=VISION_MODEL, max_tokens=2000,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                             "data": base64.b64encode(image).decode()}},
                {"type": "text", "text": prompt}]}],
        )
    except anthropic.APIStatusError as e:
        return {"ok": False, "error": f"vision service error {e.status_code}"}
    except anthropic.APIConnectionError:
        return {"ok": False, "error": "could not reach the vision service"}
    if msg.stop_reason == "refusal":
        return {"ok": False, "error": "vision service declined"}
    text = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"ok": False, "error": "could not read the display"}
    try:
        j = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"ok": False, "error": "could not read the display"}
    if not j.get("legible"):
        return {"ok": False, "error": "display not legible; retake the photo"}
    try:
        from decimal import Decimal
        v = Decimal(j["reading"])
    except Exception:
        return {"ok": False, "error": "display not legible; retake the photo"}
    unit = j.get("unit", "g")
    mg = int(v * 1000) if unit == "g" else int(v) if unit == "mg" else None
    if mg is None:
        return {"ok": False, "error": f"unexpected unit {unit}"}
    return {"ok": True, "value_mg": mg, "raw": j, "needs_confirmation": True}

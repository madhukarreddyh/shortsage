"""Gemini text generation through the connected Gemini credential.

Fallback path for AI highlights when no API key is stored in the app
(no ``GEMINI_API_KEY`` env var, no ``backend/data/gemini_secret.json``).
The credential lives in Muse's connector store (``custom.gemini``) and
is NEVER readable here: this module asks authd for an ``hsurr:``
surrogate and the runtime swaps in the real key on the approved
outbound request to generativelanguage.googleapis.com — exactly like
the ``gemini_text.py`` helper in the connector's bin directory.

Priority (see ai_providers.py): stored key first, this connector
second. HTTP 429 means Google rate-limited the key — the caller
must stop, not retry. API_KEY_INVALID means the stored connector
credential is wrong — the admin must reconnect it.
"""
import json
import urllib.error
import urllib.request

_CONNECTOR_NAME = "custom.gemini"
_HOST = "generativelanguage.googleapis.com"
_DYNAMIC_CREDENTIALS_PATH = "/opt/muse/skills/custom-connector-setup/bin"

_connector_checked: bool | None = None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def connector_available() -> bool:
    """True when the connector surrogate can be obtained. Cached —
    the check is a local socket round-trip to authd."""
    global _connector_checked
    if _connector_checked is not None:
        return _connector_checked
    try:
        import sys
        sys.path.insert(0, _DYNAMIC_CREDENTIALS_PATH)
        from dynamic_credentials import dynamic_credential_entry
        entry = dynamic_credential_entry(_CONNECTOR_NAME)
        _connector_checked = bool(entry)
    except Exception:  # noqa: BLE001 - any failure means "not available"
        _connector_checked = False
    return _connector_checked


def generate_text(prompt: str, model: str = "gemini-3.5-flash-lite") -> str:
    """Send one text prompt to the model via the connector credential.
    Returns the model's reply text ("" when the response has none).
    Raises ValueError with plain words on failure."""
    import sys
    sys.path.insert(0, _DYNAMIC_CREDENTIALS_PATH)
    try:
        from dynamic_credentials import add_surrogate_to_request, read_json_response
    except Exception as e:
        raise ValueError("AI highlights are unavailable — the connected AI credential cannot be reached.") from e
    url = f"https://{_HOST}/v1beta/models/{model}:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        # Thinking MINIMAL: this is a small JSON-extraction task, not
        # reasoning — and thinking tokens share the maxOutputTokens
        # budget, so a long "thought" silently truncates the reply
        # mid-JSON (seen 2026-11-22 on gemini-2.5-flash: two of three
        # replies cut at ~280 chars). gemini-3.5-flash-lite defaults
        # to MINIMAL thinking; it is set explicitly so a future
        # default change cannot reintroduce the truncation. Custom
        # temperature/top-P/top-K values are NOT supported on this
        # model (the API ignores them), so none are sent. 4096 output
        # tokens is ample headroom for a highlights list.
        "generationConfig": {"maxOutputTokens": 4096, "thinkingConfig": {"thinkingLevel": "MINIMAL"}},
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    add_surrogate_to_request(request, _CONNECTOR_NAME, allowed_hosts=[_HOST])
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=120) as response:
            payload = read_json_response(response)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        if e.code == 429:
            raise ValueError("AI highlights failed — the AI provider is rate-limiting requests right now. Try again later.") from e
        if "API_KEY_INVALID" in detail:
            raise ValueError("AI highlights failed — the connected AI credential was rejected. The admin needs to reconnect it.") from e
        raise ValueError(f"AI highlights failed — the provider returned an error (HTTP {e.code}).") from e
    except Exception as e:
        raise ValueError(f"AI highlights failed — could not reach the provider. Detail: {e}") from e
    try:
        return (payload["candidates"][0]["content"]["parts"][0]["text"] or "").strip()
    except (KeyError, IndexError, TypeError):
        return ""


def generate_content_with_images(prompt: str, images: list[tuple[str, bytes]],
                                 model: str = "gemini-3.5-flash-lite") -> str:
    """Send one text prompt PLUS inline images to the model via the
    connector credential (multimodal — Step 3a). ``images`` is a list
    of (mime_type, raw_bytes) — JPEG frames from ``visual.py``.
    Returns the model's reply text ("" when the response has none).
    Raises ValueError with plain words on failure; HTTP 429 raises
    the same rate-limit wording as generate_text so callers can
    fall back to text-only scoring instead of retrying."""
    import base64
    import sys
    sys.path.insert(0, _DYNAMIC_CREDENTIALS_PATH)
    try:
        from dynamic_credentials import add_surrogate_to_request, read_json_response
    except Exception as e:
        raise ValueError("AI highlights are unavailable — the connected AI credential cannot be reached.") from e
    parts: list[dict] = [{"text": prompt}]
    for mime_type, raw in images or []:
        if not raw:
            continue
        parts.append({"inlineData": {
            "mimeType": mime_type or "image/jpeg",
            "data": base64.b64encode(raw).decode("ascii"),
        }})
    url = f"https://{_HOST}/v1beta/models/{model}:generateContent"
    body = {
        "contents": [{"parts": parts}],
        # Thinking MINIMAL, same as generate_text: this is a small
        # JSON-extraction task and thinking tokens share the
        # maxOutputTokens budget on gemini-3.5-flash-lite. Custom
        # temperature/top-P/top-K values are NOT supported on this
        # model, so none are sent.
        "generationConfig": {"maxOutputTokens": 4096, "thinkingConfig": {"thinkingLevel": "MINIMAL"}},
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    add_surrogate_to_request(request, _CONNECTOR_NAME, allowed_hosts=[_HOST])
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=120) as response:
            payload = read_json_response(response)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        if e.code == 429:
            raise ValueError("AI highlights failed — the AI provider is rate-limiting requests right now. Try again later.") from e
        if "API_KEY_INVALID" in detail:
            raise ValueError("AI highlights failed — the connected AI credential was rejected. The admin needs to reconnect it.") from e
        raise ValueError(f"AI highlights failed — the provider returned an error (HTTP {e.code}).") from e
    except Exception as e:
        raise ValueError(f"AI highlights failed — could not reach the provider. Detail: {e}") from e
    try:
        return (payload["candidates"][0]["content"]["parts"][0]["text"] or "").strip()
    except (KeyError, IndexError, TypeError):
        return ""

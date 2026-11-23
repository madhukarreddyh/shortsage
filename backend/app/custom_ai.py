"""Admin-managed custom AI providers for ShortSage (OpenAI-compatible).

The admin can add ANY custom AI key + model from /handrika/ai — any
OpenAI-compatible /chat/completions endpoint (OpenAI, Ollama,
together.ai, a self-hosted model, GPT-style services, …). Each
provider has a name, base URL, model, API key and priority (its
place in the highlight chain). The chain tries them in priority
order after OpenRouter and before the local rule picker.

Storage (same pattern as turnstile.py / the other admin secrets):
- ``backend/data/custom_ai_providers.json`` — the provider records
  (name, base URL, model, enabled, priority, last-test result).
  The API key is NEVER in this file.
- ``backend/data/custom_ai_secrets.json`` (0600) — ``{provider_id:
  api_key}``. No GET ever returns a key; the list view only says
  ``key_set: true``.
- ``SHORTSAGE_CUSTOM_AI_DATA_DIR`` env override (tests point it at
  a temp dir so no test can touch the live providers).

Privacy: a custom provider receives the video transcript — the same
text OpenRouter receives today — so it can pick highlights. Only
providers the admin added here are ever contacted, and only from
the server (the frontend never sees a key).

The provider HTTP call itself lives in ai_providers.py
(``CustomAIProvider``) so the whole highlight chain stays in one
place; this module owns storage, validation and the test call.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

_ENV_DIR = os.environ.get("SHORTSAGE_CUSTOM_AI_DATA_DIR")
DATA_DIR = Path(_ENV_DIR) if _ENV_DIR else Path(__file__).resolve().parent.parent / "data"
PROVIDERS_FILE = DATA_DIR / "custom_ai_providers.json"
SECRETS_FILE = DATA_DIR / "custom_ai_secrets.json"

MAX_NAME_LEN = 80
MAX_URL_LEN = 500
MAX_MODEL_LEN = 200
MAX_KEY_LEN = 2000
MAX_PROVIDERS = 20


def chat_url(base_url: str) -> str:
    """The /chat/completions endpoint for a base URL. If the admin
    pasted the full completions URL already, use it as-is; otherwise
    append the standard path."""
    base = (base_url or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _validate_name(name: object) -> str:
    clean = str(name or "").strip()
    if not clean:
        raise ValueError("Provider name cannot be empty.")
    if len(clean) > MAX_NAME_LEN:
        raise ValueError(f"Provider name must be {MAX_NAME_LEN} characters or fewer.")
    return clean


def _validate_base_url(url: object) -> str:
    clean = str(url or "").strip()
    if not clean:
        raise ValueError("Base URL cannot be empty.")
    if len(clean) > MAX_URL_LEN:
        raise ValueError(f"Base URL must be {MAX_URL_LEN} characters or fewer.")
    if " " in clean or "\n" in clean or "\t" in clean:
        raise ValueError("Base URL cannot contain spaces.")
    if not (clean.startswith("https://") or clean.startswith("http://")):
        raise ValueError("Base URL must start with https:// (or http:// for a local server).")
    return clean.rstrip("/")


def _validate_model(model: object) -> str:
    clean = str(model or "").strip()
    if not clean:
        raise ValueError("Model cannot be empty.")
    if len(clean) > MAX_MODEL_LEN:
        raise ValueError(f"Model must be {MAX_MODEL_LEN} characters or fewer.")
    return clean


def _validate_key(key: object) -> str:
    clean = str(key or "").strip()
    if not clean:
        raise ValueError("API key cannot be empty.")
    if len(clean) > MAX_KEY_LEN:
        raise ValueError(f"API key must be {MAX_KEY_LEN} characters or fewer.")
    return clean


def _load_json(path: Path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default
    return data if isinstance(data, type(default)) else default


def _atomic_write(path: Path, payload: dict | list, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_providers() -> list[dict]:
    """All providers, sorted by priority (then creation time)."""
    providers = _load_json(PROVIDERS_FILE, [])
    if not isinstance(providers, list):
        return []
    clean = [p for p in providers if isinstance(p, dict) and p.get("id")]
    clean.sort(key=lambda p: (int(p.get("priority", 0)), int(p.get("created_at", 0))))
    return clean


def _save_providers(providers: list[dict]) -> None:
    _atomic_write(PROVIDERS_FILE, providers)


def load_secrets() -> dict:
    secrets = _load_json(SECRETS_FILE, {})
    return secrets if isinstance(secrets, dict) else {}


def _save_secrets(secrets: dict) -> None:
    _atomic_write(SECRETS_FILE, secrets, mode=0o600)


def public_view(provider: dict) -> dict:
    """The admin-facing shape — everything except the key. The list
    and detail responses use this, so a key can never leak."""
    base_url = str(provider.get("base_url") or "")
    return {
        "id": provider.get("id"),
        "name": provider.get("name"),
        "base_url": base_url,
        "endpoint_url": chat_url(base_url),
        "model": provider.get("model"),
        "enabled": bool(provider.get("enabled", True)),
        "priority": int(provider.get("priority", 0)),
        "key_set": bool(load_secrets().get(provider.get("id"))),
        "created_at": int(provider.get("created_at", 0)),
        "updated_at": int(provider.get("updated_at", 0)),
        "last_tested_at": provider.get("last_tested_at"),
        "last_test_ok": provider.get("last_test_ok"),
        "last_test_error": provider.get("last_test_error"),
    }


def find_by_name(name: str, exclude_id: str | None = None) -> dict | None:
    clean = (name or "").strip().lower()
    for p in load_providers():
        if p.get("name", "").strip().lower() == clean and p.get("id") != exclude_id:
            return p
    return None


def get_provider(provider_id: str) -> dict | None:
    for p in load_providers():
        if p.get("id") == provider_id:
            return p
    return None


def get_secret(provider_id: str) -> str | None:
    key = load_secrets().get(provider_id)
    return str(key).strip() if key else None


def enabled_providers_with_keys() -> list[dict]:
    """Enabled providers in chain order, each with its key attached.
    Internal use only (the highlight chain) — never returned by an
    endpoint. A provider whose key went missing is skipped."""
    secrets = load_secrets()
    out = []
    for p in load_providers():
        if not p.get("enabled", True):
            continue
        key = secrets.get(p.get("id"))
        if not key:
            continue
        entry = dict(p)
        entry["api_key"] = str(key)
        out.append(entry)
    return out


def add_provider(name: str, base_url: str, model: str, api_key: str, enabled: bool = True) -> dict:
    """Create a provider (key required). Raises ValueError on bad
    input. Duplicate names are checked by the caller (409)."""
    clean_name = _validate_name(name)
    clean_url = _validate_base_url(base_url)
    clean_model = _validate_model(model)
    clean_key = _validate_key(api_key)
    providers = load_providers()
    if len(providers) >= MAX_PROVIDERS:
        raise ValueError(f"At most {MAX_PROVIDERS} custom providers can be added.")
    now = int(time.time())
    provider = {
        "id": f"cap_{uuid.uuid4().hex[:12]}",
        "name": clean_name,
        "base_url": clean_url,
        "model": clean_model,
        "enabled": bool(enabled),
        "priority": (max((int(p.get("priority", 0)) for p in providers), default=-1) + 1),
        "created_at": now,
        "updated_at": now,
        "last_tested_at": None,
        "last_test_ok": None,
        "last_test_error": None,
    }
    providers.append(provider)
    _save_providers(providers)
    secrets = load_secrets()
    secrets[provider["id"]] = clean_key
    _save_secrets(secrets)
    return provider


def update_provider(provider_id: str, patch: dict) -> dict | None:
    """Apply a partial update. `api_key: None` (or absent) keeps the
    stored key; a non-empty key replaces it. Raises ValueError on
    bad input. Returns the updated record, or None when unknown."""
    providers = load_providers()
    target = None
    for p in providers:
        if p.get("id") == provider_id:
            target = p
            break
    if target is None:
        return None
    if patch.get("name") is not None:
        target["name"] = _validate_name(patch["name"])
    if patch.get("base_url") is not None:
        target["base_url"] = _validate_base_url(patch["base_url"])
    if patch.get("model") is not None:
        target["model"] = _validate_model(patch["model"])
    if patch.get("enabled") is not None:
        target["enabled"] = bool(patch["enabled"])
    if patch.get("api_key") is not None:
        new_key = _validate_key(patch["api_key"])
        secrets = load_secrets()
        secrets[provider_id] = new_key
        _save_secrets(secrets)
    target["updated_at"] = int(time.time())
    _save_providers(providers)
    return target


def delete_provider(provider_id: str) -> bool:
    """Delete a provider and its key. Returns False when unknown."""
    providers = load_providers()
    kept = [p for p in providers if p.get("id") != provider_id]
    if len(kept) == len(providers):
        return False
    _save_providers(kept)
    secrets = load_secrets()
    secrets.pop(provider_id, None)
    _save_secrets(secrets)
    return True


def reorder_providers(ids: list[str]) -> list[dict]:
    """Set the chain order from an exact permutation of the existing
    provider ids. Raises ValueError when the list is not exactly
    the current set (missing, extra or duplicate ids)."""
    providers = load_providers()
    current = [p.get("id") for p in providers]
    if not isinstance(ids, list) or sorted(ids) != sorted(current) or len(ids) != len(set(ids)):
        raise ValueError("Reorder needs the full list of provider ids, each exactly once.")
    by_id = {p.get("id"): p for p in providers}
    now = int(time.time())
    for priority, pid in enumerate(ids):
        by_id[pid]["priority"] = priority
        by_id[pid]["updated_at"] = now
    ordered = [by_id[pid] for pid in ids]
    _save_providers(ordered)
    return ordered


def record_test_result(provider_id: str, ok: bool, detail: str) -> None:
    """Store the last test outcome on the provider record."""
    providers = load_providers()
    for p in providers:
        if p.get("id") == provider_id:
            p["last_tested_at"] = int(time.time())
            p["last_test_ok"] = bool(ok)
            p["last_test_error"] = None if ok else str(detail or "")[:300]
            p["updated_at"] = int(time.time())
            break
    else:
        return
    _save_providers(providers)


def test_provider(provider_id: str) -> dict:
    """Server-side connectivity test for one provider: a tiny chat
    completion ("Reply with exactly this word: ok") against its real
    endpoint with its stored key. Returns {"ok", "detail",
    "status_code"}. Never raises — a failure is a result, reported
    honestly, and stored on the provider record."""
    from . import ai_providers as ai_mod

    provider = get_provider(provider_id)
    if provider is None:
        return {"ok": False, "detail": "Provider not found.", "status_code": None}
    key = get_secret(provider_id)
    if not key:
        return {"ok": False, "detail": "No API key is stored for this provider.", "status_code": None}
    cp = ai_mod.CustomAIProvider(
        provider.get("name") or "custom",
        provider.get("base_url") or "",
        provider.get("model") or "",
        key,
    )
    ok, detail, status = cp.test_connection()
    record_test_result(provider_id, ok, detail)
    return {"ok": ok, "detail": detail, "status_code": status}

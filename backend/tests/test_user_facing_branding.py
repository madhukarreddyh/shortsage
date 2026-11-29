"""User-facing branding guard for ShortSage (Step 5, 2026-11-25).

Branding rule (user decision 2026-11-25): NEVER name the AI
providers anywhere the user can see — no "Scribe", "ElevenLabs",
"Whisper", "Gemini", "OpenAI", no model names (tiny/small/medium/
large-v3/turbo, faster-whisper, scribe_v2). User-facing surfaces say
"ShortSage" only. Backend code, logs and ADMIN pages (handrika/*)
MAY keep technical labels — the admin is the owner and needs them.

This test scans the user-facing sources and fails if a banned name
remains. It does NOT scan backend code or logs (allowed), and it
excludes the admin pages and the admin-only API helpers in
lib/api.ts (their names/strings reach the admin page only).

It also proves the masking the server applies to the analysis
record users see (provider/model/fallback_reason -> "pro" /
"standard" / plain reason words) and that the user-facing upgrade
messages carry no banned names.

Run:  backend/.venv/bin/python backend/tests/test_user_facing_branding.py
Exits 0 only when every check passes.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent  # repo root
FRONTEND = ROOT / "frontend" / "src"
BACKEND = ROOT / "backend" / "app"
DOCS = ROOT / "docs"

# Banned anywhere the user can see (case-sensitive: the lowercase
# code identifiers whisper_fn / fake_whisper are backend code and
# are never scanned here).
BANNED = [
    "Scribe", "ElevenLabs", "Whisper", "Gemini", "OpenAI",
    "faster-whisper", "scribe_v2", "scribe_v3", "large-v3", "large_v3",
    "tiny model", "small model", "medium model", "turbo model",
    "gpt-", "GPT-4", "claude",
]

# Lines in lib/api.ts that name the admin-only Scribe settings
# helpers — they reach the handrika/scribe admin page only, never a
# user page. Every allowlisted fragment is exact so a NEW banned
# name elsewhere in the file still fails.
API_ADMIN_ALLOWLIST = [
    "Scribe settings (admin)",
    "Free users transcribe with local Whisper (Indian languages +",
    "English only); paid users use ElevenLabs Scribe.",
    "ScribeSettings",
    "fetchScribeSettings",
    "adminUpdateScribe",
    "adminTestScribe",
    "fetchScribeUsage",
    "Could not load Scribe settings",
    "Could not save Scribe settings",
    "Scribe test failed",
    "Could not load Scribe usage",
    "from faster-whisper",
    "Custom AI providers (admin-managed, OpenAI-compatible)",
]

# The "Whispering" emotion badge (app/dashboard/projects/[id]/page.tsx,
# EMOTION_LABELS map) — the plain-word label for a clip where someone is
# whispering, one of the emotions the user ordered. It is NOT the
# provider name: no user reads "Whispering" on a clip badge as a
# transcription provider, exactly like "Shouting" / "Crying" next to
# it. Exact fragment so any other "Whisper" in user-facing copy still
# fails.
EMOTION_LABEL_ALLOWLIST = [
    "whispering: 'Whispering',",
]

CHECKS = 0
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


def banned_in_line(line: str) -> str | None:
    for token in BANNED:
        if token in line:
            return token
    return None


def scan_frontend() -> None:
    print("-- frontend user-facing sources (handrika/* excluded) --")
    hits: list[str] = []
    for path in sorted(FRONTEND.rglob("*")):
        if not path.is_file() or path.suffix not in (".tsx", ".ts"):
            continue
        rel = path.relative_to(FRONTEND)
        if rel.parts[0] == "app" and len(rel.parts) > 1 and rel.parts[1] == "handrika":
            continue
        if str(rel) == "components/AdminShell.tsx":
            continue
        for i, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            token = banned_in_line(line)
            if not token:
                continue
            if str(rel) == "lib/api.ts" and any(a in line for a in API_ADMIN_ALLOWLIST):
                continue
            if any(a in line for a in EMOTION_LABEL_ALLOWLIST):
                continue
            hits.append(f"{rel}:{i}: {token} :: {line.strip()[:120]}")
    check("frontend-no-banned-names", not hits, "; ".join(hits[:5]))


def scan_backend_messages() -> None:
    print("-- backend user-facing messages --")
    sys.path.insert(0, str(BACKEND.parent))
    from app import hybrid_stt as hybrid_mod  # noqa: E402

    # The language-gate upgrade message is GONE with the gate (user
    # decision 2026-11-25: all plans include all languages — no
    # language is ever refused for any plan). The constant, the
    # exception and the free-only set must not exist any more.
    check("message-language-gate-gone",
          not hasattr(hybrid_mod, "UPGRADE_MESSAGE")
          and not hasattr(hybrid_mod, "LanguageNotAllowedError")
          and not hasattr(hybrid_mod, "FREE_LANGUAGES"))
    # The 402 message is built from the CURRENT Pro display name
    # (an admin rename must not leave a stale name in user copy).
    msg = hybrid_mod.pro_upgrade_message()
    token = banned_in_line(msg)
    check("message-pro-upgrade-clean", token is None, token or "")
    check("message-pro-upgrade-uses-locked-name",
          "ShortSage Pro" in msg, msg)
    # The masking helpers: provider/model/fallback -> plain labels.
    check("mask-scribe-is-pro",
          hybrid_mod.public_quality_label("scribe", "scribe_v2") == "pro")
    check("mask-scribe-v3-is-pro",
          hybrid_mod.public_quality_label("scribe", "scribe_v3") == "pro")
    check("mask-whisper-is-standard",
          hybrid_mod.public_quality_label("whisper", "tiny") == "standard")
    check("mask-fallback-scribe-disabled",
          hybrid_mod.public_fallback_reason("scribe_disabled") == "pro_unavailable")
    check("mask-fallback-cap",
          hybrid_mod.public_fallback_reason("cap: user cap") == "pro_limit")
    check("mask-fallback-error",
          hybrid_mod.public_fallback_reason("scribe_error: 500") == "pro_error")
    check("mask-fallback-none", hybrid_mod.public_fallback_reason(None) is None)
    # No user-facing API detail= string in the main user endpoints
    # may carry a banned name.
    hits: list[str] = []
    for fname in ("main.py", "api_v1.py", "analysis.py"):
        for i, line in enumerate((BACKEND / fname).read_text().splitlines(), 1):
            if "detail=" in line or "detail =" in line:
                token = banned_in_line(line)
                if token:
                    hits.append(f"{fname}:{i}: {token}")
    check("api-detail-strings-clean", not hits, "; ".join(hits[:5]))


def scan_customer_docs() -> None:
    print("-- customer-facing docs --")
    hits: list[str] = []
    doc_files = [DOCS / "public-api-integration.md"]
    doc_files += sorted((DOCS / "public-api").rglob("*.md")) if (DOCS / "public-api").exists() else []
    for path in doc_files:
        for i, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            token = banned_in_line(line)
            if token:
                hits.append(f"{path.relative_to(ROOT)}:{i}: {token}")
    check("customer-docs-no-banned-names", not hits, "; ".join(hits[:5]))


def scan_picker_copy() -> None:
    print("-- picker copy (project page) --")
    page = FRONTEND / "app" / "dashboard" / "projects" / "[id]" / "page.tsx"
    text = page.read_text()
    # Locked names (user decision 2026-11-25 ~15:42 IST): the picker
    # defaults to "ShortSage Lite" / "ShortSage Pro" before the
    # server names arrive; "ShortSage Standard" must not appear.
    check("picker-has-lite", "ShortSage Lite" in text)
    check("picker-has-pro", "ShortSage Pro" in text)
    check("picker-no-standard-name", "ShortSage Standard" not in text)
    check("picker-upgrade-prompt", "Upgrade to use this" in text)
    # The picker block itself must not name a provider/model.
    m = re.search(r"function qualityPicker\(\) \{(.*?)\n  \}\n", text, re.S)
    token = banned_in_line(m.group(1)) if m else "picker-not-found"
    check("picker-copy-clean", m is not None and token is None, token or "")
    # The stale name must not appear in ANY user-facing source.
    stale: list[str] = []
    for path in sorted(FRONTEND.rglob("*")):
        if not path.is_file() or path.suffix not in (".tsx", ".ts"):
            continue
        rel = path.relative_to(FRONTEND)
        if rel.parts[0] == "app" and len(rel.parts) > 1 and rel.parts[1] == "handrika":
            continue
        if "ShortSage Standard" in path.read_text(errors="replace"):
            stale.append(str(rel))
    check("no-stale-standard-name-frontend", not stale, "; ".join(stale))
    # ... nor in the backend user-facing messages or customer docs.
    stale = []
    for fname in ("main.py", "api_v1.py", "analysis.py", "hybrid_stt.py"):
        if "ShortSage Standard" in (BACKEND / fname).read_text():
            stale.append(fname)
    if "ShortSage Standard" in (DOCS / "public-api-integration.md").read_text():
        stale.append("public-api-integration.md")
    check("no-stale-standard-name-backend-docs", not stale, "; ".join(stale))


def main() -> None:
    scan_frontend()
    scan_backend_messages()
    scan_customer_docs()
    scan_picker_copy()
    print(f"\nBranding guard: {CHECKS} checks, {len(FAILURES)} failed")
    if FAILURES:
        print("Failed:")
        for f in FAILURES:
            print(f"  - {f}")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()

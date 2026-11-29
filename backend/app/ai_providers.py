"""AI highlight providers for ShortSage (Phase 3).

The provider name (\"Gemini\" etc.) is admin/developer configuration
ONLY — it must never appear in any user-facing place (site pages,
dashboard, emails, API responses, SEO text). Users see only generic
wording such as \"AI highlights\". The provider name lives in code,
logs and admin-only responses.

Providers:
- Gemini (default): calls the Gemini API with the transcript and
  asks for the most engaging moments as JSON. Needs an API key,
  from one of three sources, in priority order: (1) the
  ``GEMINI_API_KEY`` env var, (2) the admin-stored key in
  ``backend/data/gemini_secret.json`` (0600, never returned by any
  GET), (3) the connected Gemini credential in Muse's connector
  store (``custom.gemini``) via ``app/gemini_connector.py`` — the
  key itself is never readable by the app; authd swaps a surrogate
  in per request. Without any of the three the provider reports
  ``configured() == False`` and the analysis still delivers the
  transcript — highlights are honestly marked unavailable instead
  of being faked.
- OpenRouter (fallback, free models): the same prompt against
  OpenRouter's free OpenAI-compatible API
  (meta-llama/llama-3.3-70b-instruct:free). Needs a free key from
  openrouter.ai, stored the same way (``OPENROUTER_API_KEY`` env
  or ``backend/data/openrouter_secret.json`` 0600). No card needed;
  free models allow 50 requests/day (20/min) without credits. Used
  ONLY when the primary provider fails — a rate limit never retries
  the same provider, it switches.
- Custom providers (admin-added, OpenAI-compatible): the admin adds
  any key + model + base URL from /handrika/ai (``custom_ai.py``
  stores them; keys in a 0600 secret file, never returned). They run
  after OpenRouter in the admin-set priority order, each tried once
  — a failure or rate limit moves to the next, never retries. A
  custom provider receives the transcript, like OpenRouter does.
  Source is ``custom:<name>``.
- Local rule picker (last resort, no key, no network): when every
  AI provider fails, ``local_highlights()`` picks clips from the
  transcript with a transparent heuristic — hook words, questions,
  numbers/facts, the video's own topic words, with penalties for
  filler-heavy, very short, heavily repeated and intro/subscribe
  speech. Each pick holds one complete moment (about 15s, at least
  3 spoken parts, on segment boundaries), picks are kept at least
  10s apart, and ``filter_low_quality()`` drops thin, silent or
  near-duplicate picks from ANY source (AI or local) — keeping the
  single best clip, and saying so, rather than an empty list. The
  result is marked ``ai_status: "fallback"`` and says so plainly —
  it is a simple rule, not AI, and the user can change the
  selection freely.
  Highlights NEVER hard-fail: the transcript is always delivered,
  and the worst case is rule-picked clips, never an empty list
  pretended to be AI picks.
- ``validate_highlights()`` is provider-agnostic and pure: it
  clamps every timestamp into the real video length, drops
  zero-length and heavily overlapping clips, sorts by start time
  and enforces the plan cap (never more than 20). No provider
  output reaches the user unvalidated.
"""
import json
import os
import re

from . import clip_duration as clip_duration_mod
from . import virality as virality_mod

DATA_DIR = os.environ.get("SHORTSAGE_AI_PROVIDERS_DATA_DIR") or os.path.join(os.path.dirname(__file__), "..", "data")
GEMINI_SECRET_FILE = os.path.join(DATA_DIR, "gemini_secret.json")
OPENROUTER_SECRET_FILE = os.path.join(DATA_DIR, "openrouter_secret.json")
OPENROUTER_MODEL = "meta-llama/llama-3.3-70b-instruct:free"
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
MAX_HIGHLIGHTS_ABSOLUTE = 20
MIN_CLIP_SECONDS = 3.0
MAX_CLIP_SECONDS = 120.0


def get_gemini_api_key() -> str | None:
    """Read the Gemini API key: env first, else the 0600 secret file.
    Returns None when not configured. Never logs or returns the key
    to any API caller — this is a read helper only."""
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if key:
        return key
    try:
        with open(GEMINI_SECRET_FILE, encoding="utf-8") as f:
            data = json.load(f)
        key = str(data.get("gemini_api_key") or "").strip()
        return key or None
    except (OSError, ValueError, AttributeError):
        return None


def set_gemini_api_key(key: str) -> None:
    """Store the Gemini API key in the 0600 secret file. Raises
    ValueError for an empty key."""
    clean = (key or "").strip()
    if not clean:
        raise ValueError("API key cannot be empty.")
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = GEMINI_SECRET_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"gemini_api_key": clean}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, GEMINI_SECRET_FILE)


def get_openrouter_api_key() -> str | None:
    """Read the OpenRouter API key: env first, else the 0600 secret file.
    Returns None when not configured. Never logged or returned."""
    key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    if key:
        return key
    try:
        with open(OPENROUTER_SECRET_FILE, encoding="utf-8") as f:
            data = json.load(f)
        key = str(data.get("openrouter_api_key") or "").strip()
        return key or None
    except (OSError, ValueError, AttributeError):
        return None


def set_openrouter_api_key(key: str) -> None:
    """Store the OpenRouter API key in the 0600 secret file. Raises
    ValueError for an empty key."""
    clean = (key or "").strip()
    if not clean:
        raise ValueError("API key cannot be empty.")
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = OPENROUTER_SECRET_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"openrouter_api_key": clean}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, OPENROUTER_SECRET_FILE)


def validate_highlights(raw: object, duration_sec: float, max_clips: int,
                        max_clip_sec: float = MAX_CLIP_SECONDS) -> list[dict]:
    """Validate + clean a provider's raw highlight list. Pure function
    (no network, no state) so it is unit-testable without a key.
    Rules: list only; start/end must be numbers; clamped into
    [0, duration]; shorter than 3s or longer than max_clip_sec
    dropped (long ones are clamped to max_clip_sec when possible,
    keeping the title, and marked ``clamped: True`` so the UI can
    say the clip was shortened — never silently dropped);
    overlapping more than 50% with an already-kept clip dropped;
    sorted by start; capped at min(max_clips, 20). The default cap
    is the old 120s so existing callers keep their behaviour; the
    analysis worker passes the project's chosen max explicitly."""
    cap = max(0, min(int(max_clips or 0), MAX_HIGHLIGHTS_ABSOLUTE))
    if not isinstance(raw, list) or cap == 0 or not duration_sec or duration_sec <= 0:
        return []
    try:
        max_len = float(max_clip_sec)
    except (TypeError, ValueError):
        max_len = MAX_CLIP_SECONDS
    if max_len <= 0:
        max_len = MAX_CLIP_SECONDS
    cleaned: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("start"))
            end = float(item.get("end"))
        except (TypeError, ValueError):
            continue
        start = max(0.0, min(start, duration_sec))
        end = max(0.0, min(end, duration_sec))
        clamped = False
        if end - start > max_len:
            end = start + max_len
            clamped = True
        if end - start < MIN_CLIP_SECONDS:
            continue
        cleaned.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "title": str(item.get("title") or "Highlight").strip()[:120] or "Highlight",
            "reason": str(item.get("reason") or "").strip()[:300],
            # Virality score: three sub-scores (hook / context /
            # engagement, 0-100 each) + the combined virality_score,
            # calculated on the SERVER from the sub-scores with the
            # admin's weights (default 40/30/30) — the AI's numbers
            # are clamped, never trusted blindly. When the provider
            # gave no usable sub-scores, virality_score falls back
            # to the legacy single "score" (or None for manual
            # clips). See virality.score_breakdown().
            **virality_mod.score_breakdown(item),
            # True only when this clip was shortened to fit the
            # project's max clip length — the UI shows the note.
            "clamped": clamped,
        })
    cleaned.sort(key=lambda c: c["start"])
    kept: list[dict] = []
    for clip in cleaned:
        overlap = False
        for k in kept:
            shared = max(0.0, min(clip["end"], k["end"]) - max(clip["start"], k["start"]))
            shorter = min(clip["end"] - clip["start"], k["end"] - k["start"])
            if shorter > 0 and shared / shorter > 0.5:
                overlap = True
                break
        if not overlap:
            kept.append(clip)
        if len(kept) >= cap:
            break
    return kept


def _clean_score(raw: object) -> int | None:
    """Parse a virality score into an int 0-100, or None when the
    provider did not give a usable one."""
    try:
        value = int(round(float(raw)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return max(0, min(100, value))


_HIGHLIGHT_PROMPT = """You are an editor picking viral short clips from a long video transcript.
The video is {duration:.0f} seconds long. The transcript below has [start-end seconds] timestamps.
Pick the {max_clips} most engaging, self-contained moments — hooks, surprises, strong opinions, clear tips, emotional peaks.
A clip is only worth picking when ALL of these are true:
- ONE complete moment: a clear start and a clear payoff inside the clip. Never cut mid-sentence and never end before the point lands. The clip must make sense with NO context from the rest of the video — a stranger who never saw the video must understand it.
- A hook in the first 3 seconds: the first thing said grabs attention (a bold claim, a question, a surprising fact, a strong emotion).
- A reason to share: emotion, surprise, a payoff, a useful fact, or a strong opinion.
For EACH clip also give three sub-scores, each 0-100, plus a one-line score_reason naming what drives them:
- hook_score: how strongly the first 3 seconds grab attention (a bold claim, a question, a surprising fact, a strong emotion).
- context_score: how well the clip stands alone — a stranger who never saw the video must understand it, with a clear start and a payoff inside the clip.
- engagement_score: how likely it is to be watched to the end and shared (emotion, surprise, a useful fact, a strong opinion).
90+ on a sub-score means excellent, 70-89 strong, 50-69 decent, below 50 weak. Add a one-line reason that names the hook in the first 3 seconds and the payoff.
REJECT these, no matter how loud or long they are:
- channel intros and outros ("welcome back", "hey guys", "thanks for watching")
- "like and subscribe" asks, bell reminders, sponsor reads and ad reads
- dead air, music-only stretches, or filler-only speech ("um", "uh", "you know", "so yeah")
- the same phrase repeated or looped
- moments that only make sense if you saw the rest of the video
- a moment that starts mid-sentence or ends before the point lands
Rules:
- Every clip must be 15 to {max_clip} seconds long (never shorter, never longer).
- start and end must be inside 0..{duration:.0f} and match the transcript timestamps — start and end on a segment boundary, never in the middle of a spoken line.
- Do not invent words the speaker did not say.
- Answer with JSON ONLY: a list like [{{"start": 12.5, "end": 48.0, "title": "Why X matters", "reason": "Hook: bold claim in 2s. Payoff: the answer lands at 40s.", "hook_score": 90, "context_score": 82, "engagement_score": 85, "score_reason": "Hook in 2s + emotional peak"}}].
- No markdown fences, no extra text.
Transcript:
{transcript}
"""


def _transcript_with_timestamps(segments: list[dict], max_chars: int = 12000) -> str:
    lines = []
    total = 0
    for seg in segments:
        line = f"[{seg.get('start', 0):.1f}-{seg.get('end', 0):.1f}] {seg.get('text', '')}"
        total += len(line)
        if total > max_chars:
            break
        lines.append(line)
    return "\n".join(lines)


class GeminiProvider:
    """The default AI provider. Internal name only — never shown to users."""

    internal_name = "gemini"

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model = model

    def configured(self) -> bool:
        if get_gemini_api_key() is not None:
            return True
        try:
            from . import gemini_connector
            return gemini_connector.connector_available()
        except Exception:  # noqa: BLE001 - connector path unavailable
            return False

    def suggest_highlights(self, segments: list[dict], duration_sec: float, max_clips: int, max_clip_sec: float = clip_duration_mod.DEFAULT_MAX_CLIP_SEC) -> list[dict]:
        """Call the API and return validated highlights. Raises
        ValueError with plain words when no key/credential is set up,
        the package is missing, or the API call fails. Stored key
        first (SDK path); otherwise the connected credential (REST
        path via gemini_connector) — same prompt, same validation."""
        transcript = _transcript_with_timestamps(segments)
        if not transcript.strip():
            return []
        prompt = _HIGHLIGHT_PROMPT.format(
            duration=duration_sec, max_clips=max(1, min(int(max_clips or 1), MAX_HIGHLIGHTS_ABSOLUTE)),
            max_clip=int(max_clip_sec),
            transcript=transcript,
        )
        key = get_gemini_api_key()
        if key:
            try:
                import google.generativeai as genai
            except ImportError as e:
                raise ValueError("AI highlights are unavailable — the AI provider package is not installed on this server.") from e
            genai.configure(api_key=key)
            try:
                model = genai.GenerativeModel(self.model)
                # Generous output budget: thinking tokens spend from
                # the same budget, and a short budget silently
                # truncates the reply mid-JSON. No temperature is
                # sent: gemini-3.5-flash-lite does not support custom
                # temperature/top-P/top-K values. (The installed
                # google-generativeai SDK has no thinking-level knob;
                # the connector/REST path sets thinkingLevel MINIMAL.)
                resp = model.generate_content(
                    prompt,
                    generation_config=genai.GenerationConfig(max_output_tokens=8192),
                )
                text = (getattr(resp, "text", "") or "").strip()
            except Exception as e:
                raise ValueError(f"AI highlights failed — the provider returned an error. Detail: {e}") from e
        else:
            try:
                from . import gemini_connector
            except Exception as e:
                raise ValueError("AI highlights are not set up yet — the admin needs to add the AI provider key.") from e
            if not gemini_connector.connector_available():
                raise ValueError("AI highlights are not set up yet — the admin needs to add the AI provider key.")
            text = gemini_connector.generate_text(prompt, model=self.model)
        if not text:
            return []
        # Tolerate markdown fences if the model adds them.
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            raw = json.loads(text)
        except ValueError as e:
            raise ValueError("AI highlights failed — the provider returned unreadable output.") from e
        return validate_highlights(raw, duration_sec, max_clips, max_clip_sec)

    def generate_text(self, prompt: str, max_output_tokens: int = 4096) -> tuple[str, dict | None]:
        """One raw text completion from the model (no highlight
        validation) — for translation, B-roll keywords and other
        small JSON tasks. Same transport as suggest_highlights:
        stored key (SDK path) first, else the connected credential
        (REST path). Returns (text, usage) where usage is
        {prompt_tokens, completion_tokens, total_tokens} when the
        provider reports it, else None (the caller then estimates
        from character counts). Raises ValueError on any failure."""
        prompt = (prompt or "").strip()
        if not prompt:
            return "", None
        key = get_gemini_api_key()
        if key:
            try:
                import google.generativeai as genai
            except ImportError as e:
                raise ValueError("AI text generation is unavailable — the AI provider package is not installed on this server.") from e
            genai.configure(api_key=key)
            try:
                model = genai.GenerativeModel(self.model)
                resp = model.generate_content(
                    prompt,
                    generation_config=genai.GenerationConfig(
                        max_output_tokens=max(256, min(int(max_output_tokens or 4096), 8192))),
                )
                text = (getattr(resp, "text", "") or "").strip()
            except Exception as e:
                raise ValueError(f"AI text generation failed — the provider returned an error. Detail: {e}") from e
            usage = None
            try:
                meta = getattr(resp, "usage_metadata", None)
                if meta is not None:
                    usage = {
                        "prompt_tokens": int(getattr(meta, "prompt_token_count", 0) or 0),
                        "completion_tokens": int(getattr(meta, "candidates_token_count", 0) or 0),
                        "total_tokens": int(getattr(meta, "total_token_count", 0) or 0),
                    }
            except (TypeError, ValueError, AttributeError):
                usage = None
            return text, usage
        try:
            from . import gemini_connector
        except Exception as e:
            raise ValueError("AI text generation is not set up yet — the admin needs to add the AI provider key.") from e
        if not gemini_connector.connector_available():
            raise ValueError("AI text generation is not set up yet — the admin needs to add the AI provider key.")
        return gemini_connector.generate_text(prompt, model=self.model), None

    def generate_with_images(self, prompt: str, images: list[tuple[str, bytes]],
                             max_output_tokens: int = 4096) -> str:
        """One multimodal completion: text prompt + inline images
        (JPEG frames from ``visual.py``). Same dual transport as
        ``generate_text`` — stored key (SDK path, inline-data parts)
        first, else the connected credential (REST path via
        ``gemini_connector.generate_content_with_images``). Returns
        the model's reply text. Raises ValueError on any failure; a
        rate limit raises the rate-limit wording so the caller
        falls back to text-only scoring instead of retrying."""
        prompt = (prompt or "").strip()
        if not prompt:
            return ""
        if not images:
            raise ValueError("AI visual scoring needs at least one frame.")
        key = get_gemini_api_key()
        if key:
            try:
                import google.generativeai as genai
            except ImportError as e:
                raise ValueError("AI visual scoring is unavailable — the AI provider package is not installed on this server.") from e
            genai.configure(api_key=key)
            try:
                model = genai.GenerativeModel(self.model)
                parts: list = [prompt]
                for mime_type, raw in images:
                    parts.append({"mime_type": mime_type or "image/jpeg", "data": raw})
                resp = model.generate_content(
                    parts,
                    generation_config=genai.GenerationConfig(
                        max_output_tokens=max(256, min(int(max_output_tokens or 4096), 8192))),
                )
                return (getattr(resp, "text", "") or "").strip()
            except Exception as e:
                detail = str(e)
                if "429" in detail or "ResourceExhausted" in detail or "quota" in detail.lower():
                    raise ValueError("AI highlights failed — the AI provider is rate-limiting requests right now. Try again later.") from e
                raise ValueError(f"AI visual scoring failed — the provider returned an error. Detail: {e}") from e
        try:
            from . import gemini_connector
        except Exception as e:
            raise ValueError("AI visual scoring is not set up yet — the admin needs to add the AI provider key.") from e
        if not gemini_connector.connector_available():
            raise ValueError("AI visual scoring is not set up yet — the admin needs to add the AI provider key.")
        return gemini_connector.generate_content_with_images(prompt, images, model=self.model)


def get_provider() -> GeminiProvider:
    """The active AI provider (Gemini today; the abstraction lets a
    custom provider plug in later without touching the pipeline)."""
    return GeminiProvider()


def _httpx_client():
    """httpx client that honours the VM's egress proxy (direct egress
    does not work here) and trusts the egress CA. Same pattern as
    supabase_auth — verification stays ON."""
    import httpx

    verify = os.getenv("SSL_CERT_FILE") or True
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    return httpx.Client(timeout=httpx.Timeout(30.0), trust_env=False, proxy=proxy, verify=verify)


def _client_for_url(url: str):
    """httpx client for a provider URL. Loopback hosts (a local
    Ollama / self-hosted model) go direct — the egress proxy times
    out on 127.0.0.1 — everything else uses the egress proxy, like
    _httpx_client()."""
    import httpx
    from urllib.parse import urlparse

    host = (urlparse(url or "").hostname or "").lower()
    proxy = None
    if host not in ("127.0.0.1", "localhost", "::1"):
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(30.0), trust_env=False, proxy=proxy, verify=verify)


class CustomAIProvider:
    """An admin-added OpenAI-compatible provider (any key + model +
    base URL). Internal name only — never shown to users. One
    instance per provider record; the stored key is passed in by
    the caller (custom_ai.py), never read from the request."""

    internal_name = "custom"

    def __init__(self, name: str, base_url: str, model: str, api_key: str):
        self.name = (name or "custom").strip() or "custom"
        self.base_url = (base_url or "").strip().rstrip("/")
        self.model = (model or "").strip()
        self.api_key = (api_key or "").strip()

    @staticmethod
    def chat_url(base_url: str) -> str:
        base = (base_url or "").strip().rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def configured(self) -> bool:
        return bool(self.api_key) and bool(self.model) and bool(self.base_url)

    def suggest_highlights(self, segments: list[dict], duration_sec: float, max_clips: int, max_clip_sec: float = clip_duration_mod.DEFAULT_MAX_CLIP_SEC) -> list[dict]:
        """Same prompt and validation as the other providers, over
        the provider's /chat/completions endpoint. Raises ValueError
        with plain words on any failure (no key, rate limit, bad
        output)."""
        transcript = _transcript_with_timestamps(segments)
        if not transcript.strip():
            return []
        if not self.configured():
            raise ValueError("AI highlights are not set up yet — the custom provider is missing its key, model or URL.")
        prompt = _HIGHLIGHT_PROMPT.format(
            duration=duration_sec, max_clips=max(1, min(int(max_clips or 1), MAX_HIGHLIGHTS_ABSOLUTE)),
            max_clip=int(max_clip_sec),
            transcript=transcript,
        )
        try:
            with _client_for_url(self.base_url) as client:
                resp = client.post(
                    self.chat_url(self.base_url),
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                        "max_tokens": 4096,
                    },
                )
        except Exception as e:  # noqa: BLE001 - network failure is a fallback trigger
            raise ValueError(f"AI highlights failed — the custom provider '{self.name}' could not be reached. Detail: {e}") from e
        if resp.status_code == 429:
            raise ValueError(f"AI highlights failed — the custom provider '{self.name}' is rate-limiting requests right now. Try again later.")
        if resp.status_code == 401:
            raise ValueError(f"AI highlights failed — the custom provider '{self.name}' rejected the API key.")
        if resp.status_code >= 400:
            raise ValueError(f"AI highlights failed — the custom provider '{self.name}' returned an error.")
        try:
            text = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ValueError(f"AI highlights failed — the custom provider '{self.name}' returned unreadable output.") from e
        if not text:
            return []
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            raw = json.loads(text)
        except ValueError as e:
            raise ValueError(f"AI highlights failed — the custom provider '{self.name}' returned unreadable output.") from e
        return validate_highlights(raw, duration_sec, max_clips, max_clip_sec)

    def generate_text(self, prompt: str, max_output_tokens: int = 4096) -> tuple[str, dict | None]:
        """One raw text completion over the provider's
        /chat/completions endpoint. Returns (text, usage) — usage
        from the response when reported, else None. Raises
        ValueError on any failure."""
        prompt = (prompt or "").strip()
        if not prompt:
            return "", None
        if not self.configured():
            raise ValueError("AI text generation is not set up yet — the custom provider is missing its key, model or URL.")
        try:
            with _client_for_url(self.base_url) as client:
                resp = client.post(
                    self.chat_url(self.base_url),
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                        "max_tokens": max(256, min(int(max_output_tokens or 4096), 8192)),
                    },
                )
        except Exception as e:  # noqa: BLE001 - network failure is a fallback trigger
            raise ValueError(f"AI text generation failed — the custom provider '{self.name}' could not be reached. Detail: {e}") from e
        if resp.status_code == 429:
            raise ValueError(f"AI text generation failed — the custom provider '{self.name}' is rate-limiting requests right now. Try again later.")
        if resp.status_code == 401:
            raise ValueError(f"AI text generation failed — the custom provider '{self.name}' rejected the API key.")
        if resp.status_code >= 400:
            raise ValueError(f"AI text generation failed — the custom provider '{self.name}' returned an error.")
        try:
            payload = resp.json()
            text = (payload["choices"][0]["message"]["content"] or "").strip()
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ValueError(f"AI text generation failed — the custom provider '{self.name}' returned unreadable output.") from e
        usage = None
        try:
            u = payload.get("usage") or {}
            usage = {
                "prompt_tokens": int(u.get("prompt_tokens") or 0),
                "completion_tokens": int(u.get("completion_tokens") or 0),
                "total_tokens": int(u.get("total_tokens") or 0),
            }
        except (TypeError, ValueError, AttributeError):
            usage = None
        return text, usage

    def test_connection(self) -> tuple[bool, str, int | None]:
        """Tiny live check: one short chat completion asking for a
        single word. Returns (ok, detail, status_code). Never
        raises — a failure is a result, reported honestly."""
        if not self.configured():
            return False, "The provider is missing its key, model or URL.", None
        try:
            with _client_for_url(self.base_url) as client:
                resp = client.post(
                    self.chat_url(self.base_url),
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": "Reply with exactly this word: ok"}],
                        "temperature": 0.0,
                        "max_tokens": 10,
                    },
                )
        except Exception as e:  # noqa: BLE001 - any network failure is a failed test
            return False, f"Could not reach the provider. Detail: {e}", None
        if resp.status_code == 401:
            return False, "The provider rejected the API key (401).", 401
        if resp.status_code == 429:
            return False, "The provider is rate-limiting requests right now (429).", 429
        if resp.status_code >= 400:
            return False, f"The provider returned an error ({resp.status_code}).", resp.status_code
        try:
            text = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        except (ValueError, KeyError, IndexError, TypeError):
            return False, "The provider answered but its reply was unreadable.", resp.status_code
        if not text:
            return False, "The provider answered with an empty reply.", resp.status_code
        return True, f"Connected — the provider answered ({resp.status_code}).", resp.status_code


class OpenRouterProvider:
    """Free-model fallback provider (OpenRouter, OpenAI-compatible
    API). Internal name only — never shown to users."""

    internal_name = "openrouter"

    def __init__(self, model: str = OPENROUTER_MODEL):
        self.model = model

    def configured(self) -> bool:
        return get_openrouter_api_key() is not None

    def suggest_highlights(self, segments: list[dict], duration_sec: float, max_clips: int, max_clip_sec: float = clip_duration_mod.DEFAULT_MAX_CLIP_SEC) -> list[dict]:
        """Same prompt and validation as Gemini, over OpenRouter's
        chat completions endpoint. Raises ValueError with plain
        words on any failure (no key, rate limit, bad output)."""
        transcript = _transcript_with_timestamps(segments)
        if not transcript.strip():
            return []
        key = get_openrouter_api_key()
        if not key:
            raise ValueError("AI highlights are not set up yet — the admin needs to add the fallback provider key.")
        prompt = _HIGHLIGHT_PROMPT.format(
            duration=duration_sec, max_clips=max(1, min(int(max_clips or 1), MAX_HIGHLIGHTS_ABSOLUTE)),
            max_clip=int(max_clip_sec),
            transcript=transcript,
        )
        try:
            import httpx

            with _httpx_client() as client:
                resp = client.post(
                    OPENROUTER_API_URL,
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                        "HTTP-Referer": "https://shortsage.example.com",
                        "X-Title": "ShortSage",
                    },
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                        "max_tokens": 4096,
                    },
                )
        except Exception as e:  # noqa: BLE001 - network failure is a fallback trigger
            raise ValueError(f"AI highlights failed — the fallback provider could not be reached. Detail: {e}") from e
        if resp.status_code == 429:
            raise ValueError("AI highlights failed — the fallback provider is rate-limiting requests right now. Try again later.")
        if resp.status_code >= 400:
            raise ValueError("AI highlights failed — the fallback provider returned an error.")
        try:
            text = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ValueError("AI highlights failed — the fallback provider returned unreadable output.") from e
        if not text:
            return []
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            raw = json.loads(text)
        except ValueError as e:
            raise ValueError("AI highlights failed — the fallback provider returned unreadable output.") from e
        return validate_highlights(raw, duration_sec, max_clips, max_clip_sec)

    def generate_text(self, prompt: str, max_output_tokens: int = 4096) -> tuple[str, dict | None]:
        """One raw text completion over OpenRouter's chat endpoint.
        Returns (text, usage) — usage from the response when the
        provider reports it, else None. Raises ValueError on any
        failure."""
        prompt = (prompt or "").strip()
        if not prompt:
            return "", None
        key = get_openrouter_api_key()
        if not key:
            raise ValueError("AI text generation is not set up yet — the admin needs to add the fallback provider key.")
        try:
            import httpx

            with _httpx_client() as client:
                resp = client.post(
                    OPENROUTER_API_URL,
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                        "HTTP-Referer": "https://shortsage.example.com",
                        "X-Title": "ShortSage",
                    },
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                        "max_tokens": max(256, min(int(max_output_tokens or 4096), 8192)),
                    },
                )
        except Exception as e:  # noqa: BLE001 - network failure is a fallback trigger
            raise ValueError(f"AI text generation failed — the fallback provider could not be reached. Detail: {e}") from e
        if resp.status_code == 429:
            raise ValueError("AI text generation failed — the fallback provider is rate-limiting requests right now. Try again later.")
        if resp.status_code >= 400:
            raise ValueError("AI text generation failed — the fallback provider returned an error.")
        try:
            payload = resp.json()
            text = (payload["choices"][0]["message"]["content"] or "").strip()
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ValueError("AI text generation failed — the fallback provider returned unreadable output.") from e
        usage = None
        try:
            u = payload.get("usage") or {}
            usage = {
                "prompt_tokens": int(u.get("prompt_tokens") or 0),
                "completion_tokens": int(u.get("completion_tokens") or 0),
                "total_tokens": int(u.get("total_tokens") or 0),
            }
        except (TypeError, ValueError, AttributeError):
            usage = None
        return text, usage


def generate_text_with_fallback(prompt: str, max_output_tokens: int = 4096) -> tuple[str, str, dict | None]:
    """One raw text completion through the provider chain: primary
    AI -> free fallback AI (OpenRouter, only when the admin
    configured a key) -> admin-added custom providers in priority
    order. Returns (text, source, usage) where source is "ai",
    "openrouter" or "custom:<name>" and usage is the provider's
    token counts when reported, else None. A rate limit NEVER
    retries the same provider — it switches. Raises ValueError
    when no provider is configured or every provider fails. There
    is NO local fallback for raw text — a translation must come
    from a real model, never from a made-up rule."""
    prompt = (prompt or "").strip()
    if not prompt:
        return "", "none", None
    last_error: str | None = None
    provider = get_provider()
    if provider.configured():
        try:
            text, usage = provider.generate_text(prompt, max_output_tokens)
            if text:
                return text, "ai", usage
            last_error = "The AI provider returned an empty reply."
        except ValueError as e:
            last_error = str(e)
    openrouter = OpenRouterProvider()
    if openrouter.configured():
        try:
            text, usage = openrouter.generate_text(prompt, max_output_tokens)
            if text:
                return text, "openrouter", usage
            last_error = "The fallback provider returned an empty reply."
        except ValueError as e:
            last_error = str(e)
    try:
        from . import custom_ai as custom_mod

        customs = custom_mod.enabled_providers_with_keys()
    except Exception:  # noqa: BLE001 - a broken custom store must not kill the call
        customs = []
    for entry in customs:
        try:
            custom = CustomAIProvider(
                entry.get("name") or "custom",
                entry.get("base_url") or "",
                entry.get("model") or "",
                entry.get("api_key") or "",
            )
            text, usage = custom.generate_text(prompt, max_output_tokens)
            if text:
                return text, f"custom:{entry.get('name') or 'custom'}", usage
            last_error = f"Custom provider '{entry.get('name') or 'custom'}' returned an empty reply."
        except ValueError as e:
            last_error = str(e)
    raise ValueError(last_error or "AI text generation is not set up yet — the admin needs to add the AI provider key.")


# --- Local rule picker (last resort: no key, no network) ---------------
# Accuracy rules (user order 2026-11-22: correct moments only, never
# useless clips). A pick must hold ONE complete moment that stands
# alone, with a hook up front. The scorer rewards hook words,
# questions, exclamations, numbers/facts and the video's own topic
# words; it penalises filler-heavy, very short and heavily repeated
# speech, and intro / subscribe / sponsor lines. Candidates are built
# from whole transcript segments (never cut mid-sentence), grouped
# until they hold a complete moment (about 15s and at least 3 spoken
# parts, never past the chosen max), and kept at least 10s apart so
# two picks never overlap or sit next to each other. A separate
# content filter (filter_low_quality) drops thin, silent or
# near-duplicate picks from ANY source — AI or local — and if it
# would drop everything it keeps the single best clip and says so.
_HOOK_WORDS = {
    "how", "why", "secret", "never", "always", "best", "mistake", "truth",
    "free", "new", "amazing", "shocking", "stop", "remember", "important",
    "first", "watch", "learn", "easy", "fast", "powerful", "unbelievable",
    "incredible", "warning", "danger", "win", "money", "rule", "trick",
    "nobody", "everyone", "exactly", "finally", "actually", "real",
    "love", "hate", "crazy", "insane", "impossible", "lies", "lie",
    "cheat", "broke", "rich", "famous", "viral", "record", "world",
    "biggest", "largest", "smallest", "last", "only", "wow", "beautiful",
    "terrible", "wrong", "right", "every", "anyone", "someone",
}

# Words that carry a shareable fact (a number, a measurement, a
# price, a count). A digit scores higher; a written-out number or
# unit still counts.
_NUMBER_WORDS = {
    "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve", "twenty", "thirty", "forty",
    "fifty", "hundred", "thousand", "million", "billion", "feet",
    "pounds", "dollars", "percent", "seconds", "minutes", "hours",
    "days", "years", "inches", "kilos", "grams", "litres",
}

# Filler words and phrases. "like" and "yeah" are deliberately NOT
# here — they are also ordinary words ("looks like", "yeah, Joey"),
# so counting them would punish normal speech.
_FILLER_WORDS = {"um", "uh", "uhh", "erm", "hmm", "basically"}
_FILLER_PHRASES = ("you know", "i mean", "sort of", "kind of", "so yeah")

# Intro / outro / subscribe / sponsor lines — never a moment on
# their own, and a segment carrying one is a weak pick.
_INTRO_PHRASES = (
    "welcome back", "welcome to my", "welcome to the channel",
    "hey guys", "hey everyone", "like and subscribe", "subscribe to",
    "subscribe for", "hit the bell", "smash that subscribe",
    "sponsored by", "this video is sponsored", "today's sponsor",
    "thank you for watching", "thanks for watching",
    "don't forget to subscribe", "see you in the next video",
)

# Common words that say nothing about the video's subject — kept
# out of the topic-word list.
_STOPWORDS = {
    "this", "that", "with", "from", "they", "them", "then", "when",
    "what", "about", "there", "here", "your", "have", "been", "will",
    "would", "could", "should", "into", "over", "just", "like",
    "really", "very", "much", "more", "most", "some", "such", "also",
    "even", "still", "back", "make", "take", "know", "think", "want",
    "need", "going", "gonna", "yeah", "okay", "right", "well", "now",
    "today", "video", "guys", "lets", "let's", "thing", "things",
    "good", "great", "little", "every", "everyone", "people",
}

_LOCAL_REASON = "Picked by an on-device rule while the AI service was busy."
_LOCAL_SCORE_REASON = (
    "Picked by an on-device rule while the AI service was busy — "
    "change the selection freely."
)
# Note appended to a clip's reason when the content filter had to
# keep it because every other pick was too thin to stand alone.
_FILTER_KEEP_NOTE = (
    " Kept as the best available moment — the other picks were too "
    "thin to stand alone."
)

# A clip must hold a complete moment: at least this long when the
# transcript allows it. When nothing reaches it, 8s is the floor —
# below that a clip cannot hold a moment at all.
_MIN_CLIP_SECONDS = 15.0
_MIN_CLIP_FLOOR_SECONDS = 8.0
# Two kept clips must be at least this far apart (end of one to
# start of the next) — never overlapping, never adjacent.
_MIN_GAP_SECONDS = 10.0
# A candidate groups spoken parts until it holds a moment: about
# 15s and at least 3 parts, at most 12 parts, never past the max.
_TARGET_CLIP_SECONDS = 15.0
_MIN_PARTS_PER_CLIP = 3
_MAX_PARTS_PER_CLIP = 12
# Sprawl guard: once a clip already holds a moment (15s+ over 2+
# parts), one more part must not push it past 30s — that would be
# two moments, not one. A single long part may still exceed 30s
# on its own (a long unbroken monologue cannot be split on a
# segment boundary).
_SPRAWL_SECONDS = 30.0
# A candidate is not worth picking when it scores below this and
# better candidates exist — returning fewer good clips beats
# padding the list with a weak one. When nothing clears the floor,
# the best available is still returned (a thin pick beats no pick;
# the content filter marks it).
_MIN_PICK_SCORE = 45


def _words(text: str) -> list[str]:
    """Lowercased words, punctuation stripped — the unit every
    text measure below works on."""
    return [
        w.strip(".,!?;:\"'()[]…-").lower()
        for w in str(text or "").split()
    ]


def _topic_words(segments: list[dict], top_n: int = 15) -> set[str]:
    """The video's own subject words: the most frequent words of
    4+ letters (excluding stopwords) that appear at least 3 times.
    Language-agnostic — it works on Romanized Telugu as well as
    English, because it only counts what the speaker keeps saying.
    A segment about the video's main subject scores higher."""
    counts: dict[str, int] = {}
    for seg in segments:
        for w in _words(seg.get("text") or ""):
            if len(w) >= 4 and w not in _STOPWORDS:
                counts[w] = counts.get(w, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return {w for w, c in ranked[:top_n] if c >= 3}


def _filler_share(words: list[str], text_lower: str) -> float:
    """Share of filler words/phrases in the word list (0-1)."""
    if not words:
        return 0.0
    hits = sum(1 for w in words if w in _FILLER_WORDS)
    for phrase in _FILLER_PHRASES:
        hits += text_lower.count(phrase)
    return hits / len(words)


def _segment_score(seg: dict, topic_words: frozenset | None = None) -> int:
    """Transparent heuristic score for one transcript segment (0-75
    — the clip score is capped at 75 so a rule pick never outranks
    a real AI pick). Rewards: a good word count, hook words,
    questions, exclamations, numbers/facts, the video's topic
    words. Penalises: very short segments, filler-heavy speech,
    heavily repeated words, intro/subscribe/sponsor lines."""
    text = str(seg.get("text") or "").strip()
    if not text:
        return 0
    words = [w for w in _words(text) if w]
    if not words:
        return 0
    lowered = text.lower()
    n = len(words)
    score = 50
    if 10 <= n <= 45:
        score += 10
    elif n > 45:
        score += 4
    word_set = set(words)
    hooks = sum(1 for w in _HOOK_WORDS if w in word_set)
    score += min(16, hooks * 8)
    if "?" in text:
        score += 6
    if "!" in text:
        score += 6
    if re.search(r"\d", text):
        score += 8
    elif word_set & _NUMBER_WORDS:
        score += 4
    if topic_words:
        hits = sum(1 for w in topic_words if w in word_set)
        score += min(8, hits * 2)
    if float(seg.get("end") or 0) - float(seg.get("start") or 0) >= 3:
        score += 2
    # Penalties.
    if n < 4:
        score -= 15
    if n >= 6:
        filler = _filler_share(words, lowered)
        if filler > 0.45:
            score -= 20
        elif filler > 0.25:
            score -= 12
    if n >= 8:
        unique = len(word_set) / n
        if unique < 0.35:
            score -= 25
        elif unique < 0.5:
            score -= 15
    if n >= 3:
        # One word said over and over ("no, no, no", a chanted
        # name) is a loop, not a moment.
        top_count = max(words.count(w) for w in word_set)
        if top_count / n > 0.5:
            score -= 20
    if any(p in lowered for p in _INTRO_PHRASES):
        # An intro / subscribe / sponsor line is never a moment,
        # however many words it has — the penalty outweighs the
        # word-count and hook bonuses above.
        score -= 30
    return max(0, min(75, score))


def _clip_text(highlight: dict, segments: list[dict]) -> str:
    """The transcript words inside a highlight's time range."""
    start = float(highlight.get("start") or 0)
    end = float(highlight.get("end") or 0)
    parts = []
    for seg in segments:
        try:
            s = float(seg.get("start") or 0)
            e = float(seg.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if e > start and s < end:
            parts.append(str(seg.get("text") or "").strip())
    return " ".join(p for p in parts if p)


def _clip_is_thin(highlight: dict, segments: list[dict]) -> str | None:
    """Why a pick is too thin to stand alone as a Short, or None
    when it is fine. Thresholds are set below what real speech
    measures: real clips run at 1+ words a second with 0.7+
    unique-word ratio, so a clip under 0.4 words a second, under
    0.4 unique ratio, or with under 5 distinct words in 10s+ is
    dead air, a loop, or filler — not a moment."""
    text = _clip_text(highlight, segments)
    words = [w for w in _words(text) if w]
    duration = max(0.0, float(highlight.get("end") or 0) - float(highlight.get("start") or 0))
    if duration >= 10.0 and len(set(words)) < 5:
        return "fewer than 5 distinct words in 10s+"
    if len(words) >= 10:
        unique = len(set(words)) / len(words)
        if unique < 0.4:
            return "mostly repeated words"
    if duration >= 15.0 and words:
        wps = len(words) / duration
        if wps < 0.4:
            return "mostly silence"
    if len(words) >= 8:
        filler = _filler_share(words, text.lower())
        if filler > 0.5:
            return "mostly filler words"
    return None


def _snap_to_boundaries(highlights: list[dict], segments: list[dict]) -> list[dict]:
    """Snap each highlight's start/end to the nearest segment
    boundary. The AI is asked for segment boundaries, but it rounds
    timestamps (3.0 for a segment that starts at 3.1) — a cut 0.1s
    inside a spoken line is still a mid-sentence cut. Snapping
    moves a cut to the closest real boundary, so no clip ever
    starts or ends in the middle of a spoken line. Local picks are
    already on boundaries, so this is a no-op for them."""
    if not highlights or not segments:
        return list(highlights)
    starts: list[float] = []
    ends: list[float] = []
    for seg in segments:
        try:
            starts.append(float(seg.get("start") or 0))
            ends.append(float(seg.get("end") or 0))
        except (TypeError, ValueError):
            continue
    if not starts:
        return list(highlights)
    snapped: list[dict] = []
    for clip in highlights:
        try:
            start = float(clip.get("start") or 0)
            end = float(clip.get("end") or 0)
        except (TypeError, ValueError):
            continue
        fixed = dict(clip)
        fixed["start"] = min(starts, key=lambda s: abs(s - start))
        fixed["end"] = min(ends, key=lambda e: abs(e - end))
        snapped.append(fixed)
    return snapped


def filter_low_quality(highlights: list[dict], segments: list[dict]) -> list[dict]:
    """Post-pick filter for ANY source (AI or local): drop picks
    that are too thin to stand alone, and drop near-duplicates
    (same words, or the same opening words in the title). Pure
    function — no network, no state. Never returns an empty list
    for a non-empty input: when every pick is thin, the single
    best-scoring clip is kept and its reason says so plainly."""
    if not highlights:
        return []
    if not segments:
        return list(highlights)
    kept: list[dict] = []
    seen_titles: list[str] = []
    for clip in highlights:
        reason = _clip_is_thin(clip, segments)
        if reason:
            continue
        title_key = " ".join(
            w for w in _words(str(clip.get("title") or ""))[:5]
        )
        if title_key and title_key in seen_titles:
            continue
        text_words = set(_words(_clip_text(clip, segments)))
        duplicate = False
        for other in kept:
            other_words = set(_words(_clip_text(other, segments)))
            if not text_words or not other_words:
                continue
            shared = len(text_words & other_words)
            if shared / min(len(text_words), len(other_words)) > 0.7:
                duplicate = True
                break
        if duplicate:
            continue
        kept.append(clip)
        if title_key:
            seen_titles.append(title_key)
    if kept:
        return kept
    # Nothing survived: keep the single best-scoring clip and say so.
    best = max(
        highlights,
        key=lambda c: (
            c.get("virality_score") if isinstance(c.get("virality_score"), (int, float))
            else c.get("score") if isinstance(c.get("score"), (int, float)) else 0,
            float(c.get("end") or 0) - float(c.get("start") or 0),
        ),
    )
    best = dict(best)
    reason = str(best.get("reason") or "").strip()
    if _FILTER_KEEP_NOTE.strip() not in reason:
        best["reason"] = (reason + _FILTER_KEEP_NOTE)[:300]
    return [best]


def _build_candidates(scored: list[tuple[dict, int]], max_clip_sec: float) -> list[dict]:
    """Group consecutive scored segments into candidate clips.
    A candidate starts at every segment (sliding window) and
    grows until it holds a complete moment — about 15s and at
    least 3 spoken parts — never past the chosen max and never
    more than 12 parts. When the last part does not end a
    sentence, up to 2 more parts are added to reach a sentence
    end, so a clip never cuts mid-sentence. A candidate's score
    is the duration-weighted average of its parts' scores."""
    candidates: list[dict] = []
    n = len(scored)
    for i in range(n):
        seg, _ = scored[i]
        start = float(seg.get("start") or 0)
        end = float(seg.get("end") or start)
        text = str(seg.get("text") or "").strip()
        j = i
        while j + 1 < n:
            nxt, _ = scored[j + 1]
            nend = float(nxt.get("end") or end)
            if nend - start > max_clip_sec:
                break
            if j - i + 1 >= _MAX_PARTS_PER_CLIP:
                break
            if end - start >= _TARGET_CLIP_SECONDS and j - i + 1 >= _MIN_PARTS_PER_CLIP:
                break
            # Sprawl guard: the clip already holds a moment — do
            # not let one more part push it past 30s.
            if (end - start >= _TARGET_CLIP_SECONDS and j - i + 1 >= 2
                    and nend - start > _SPRAWL_SECONDS):
                break
            j += 1
            end = nend
            text += " " + str(nxt.get("text") or "").strip()
        # Prefer to end on a sentence boundary: extend by up to 2
        # parts when the last part does not end one — but never
        # past the sprawl guard.
        extra = 0
        while extra < 2 and j + 1 < n and end - start < _SPRAWL_SECONDS:
            last_text = str(scored[j][0].get("text") or "").strip()
            if last_text and last_text[-1] in ".!?…":
                break
            nxt, _ = scored[j + 1]
            nend = float(nxt.get("end") or end)
            if nend - start > max_clip_sec:
                break
            if j - i + 1 >= _MAX_PARTS_PER_CLIP:
                break
            j += 1
            end = nend
            text += " " + str(nxt.get("text") or "").strip()
            extra += 1
        duration = end - start
        if duration < MIN_CLIP_SECONDS:
            continue
        total_weight = 0.0
        weighted = 0.0
        short_parts = 0
        for k in range(i, j + 1):
            s, sc = scored[k]
            w = max(0.0, float(s.get("end") or 0) - float(s.get("start") or 0))
            total_weight += w
            weighted += sc * w
            if len([x for x in _words(str(s.get("text") or "")) if x]) < 4:
                short_parts += 1
        score = int(round(weighted / total_weight)) if total_weight > 0 else 0
        # A candidate made mostly of 1-3 word fragments ("Korika."
        # "Naiti ki." ...) says nothing as a whole, however long
        # it runs — it is scattered words, not a moment.
        if short_parts > (j - i + 1) / 2:
            score -= 15
        candidates.append({
            "start": start,
            "end": end,
            "title": " ".join(text.split()[:8])[:100] or "Highlight",
            "reason": _LOCAL_REASON,
            "score": max(0, min(75, score)),
            "score_reason": _LOCAL_SCORE_REASON,
        })
    return candidates


def local_highlights(segments: list[dict], duration_sec: float, max_clips: int,
                     max_clip_sec: float = clip_duration_mod.DEFAULT_MAX_CLIP_SEC) -> list[dict]:
    """Pick clips from the transcript with a plain rule — no AI, no
    network, no key. Candidates hold one complete moment (about
    15s, at least 3 spoken parts, never past the chosen max),
    start and end on segment boundaries, and are kept at least 10s
    apart so no two picks overlap or sit next to each other.
    Thin and near-duplicate picks are filtered out; when nothing
    survives, the single best clip is kept and marked. Scores are
    capped at 75 and the reason says plainly that a rule picked
    them."""
    if not segments or not duration_sec or duration_sec <= 0:
        return []
    usable = [s for s in segments if str(s.get("text") or "").strip()]
    if not usable:
        return []
    topics = frozenset(_topic_words(usable))
    scored = [(seg, _segment_score(seg, topics)) for seg in usable]
    candidates = _build_candidates(scored, float(max_clip_sec))
    # A clip must hold a moment: prefer 15s+ candidates; when the
    # transcript has none that long, 8s+ will do; below 8s there is
    # no moment to pick (a 5s-only transcript returns []).
    pool = [c for c in candidates if c["end"] - c["start"] >= _MIN_CLIP_SECONDS]
    if not pool:
        pool = [c for c in candidates if c["end"] - c["start"] >= _MIN_CLIP_FLOOR_SECONDS]
    if not pool:
        return []
    # Spread the picks: strongest first, at least 10s apart
    # (end of one to start of the next), no duplicate titles.
    # Weak candidates (below the floor) never pad the list while
    # better ones exist; when nothing clears the floor, the best
    # available is still returned.
    pool.sort(key=lambda c: (-c["score"], c["start"]))
    cap = max(1, min(int(max_clips or 1), MAX_HIGHLIGHTS_ABSOLUTE))
    floor = _MIN_PICK_SCORE if any(c["score"] >= _MIN_PICK_SCORE for c in pool) else 0
    picked: list[dict] = []
    for use_floor in (floor, 0):
        picked = []
        for cand in pool:
            if len(picked) >= cap:
                break
            if cand["score"] < use_floor:
                continue
            far = True
            for p in picked:
                if not (cand["start"] - p["end"] >= _MIN_GAP_SECONDS
                        or p["start"] - cand["end"] >= _MIN_GAP_SECONDS):
                    far = False
                    break
            if not far:
                continue
            title_key = " ".join(w for w in _words(cand["title"])[:5])
            if title_key and any(
                title_key == " ".join(w for w in _words(p["title"])[:5])
                for p in picked
            ):
                continue
            picked.append(cand)
        if picked:
            break
    picked = filter_low_quality(picked, usable)
    return validate_highlights(picked, duration_sec, cap, max_clip_sec)


def suggest_highlights_with_fallback(segments: list[dict], duration_sec: float, max_clips: int,
                                     max_clip_sec: float = clip_duration_mod.DEFAULT_MAX_CLIP_SEC,
                                     visual_scores: dict | None = None,
                                     visual_reasons: dict | None = None,
                                     segment_emotions: dict | None = None):
    """Highlight chain: primary AI -> free fallback AI (OpenRouter,
    only when the admin configured a key) -> admin-added custom
    providers in priority order -> local rule picker.
    Returns (highlights, source, error) where source is "ai",
    "openrouter", "custom:<name>", "local" or "none". A rate limit
    NEVER retries the same provider — it switches. A provider that
    fails OR returns no usable highlights falls through to the next
    one (an empty-but-successful AI reply used to short-circuit to
    zero clips; since the gemini-3.5-flash-lite switch the model
    follows the prompt's reject rules strictly and returns [] for
    short intro-only videos, so empty now falls through like a
    failure). The local picker is the last resort so highlights
    never hard-fail while a transcript exists. Every provider is
    asked for clips no longer than max_clip_sec.
    Whatever the AI returns is passed through filter_low_quality —
    thin, silent or near-duplicate AI picks are dropped the same
    way local ones are (the local picker filters its own picks
    already, so it is not filtered twice). AI picks are also
    snapped to the nearest segment boundary first, so no clip
    ever starts or ends in the middle of a spoken line.
    Multimodal (Step 3a): ``visual_scores`` (segment index ->
    visual sub-score 0-100, from ``visual.score_segments_visual``)
    is fused into each picked clip's combined virality score AFTER
    picking, via ``virality.apply_visual_to_highlights`` — it
    changes scores, never which clips are picked, and when it is
    None/empty the picks keep exactly their text-only scores.
    Emotions (Opus-style features): ``segment_emotions`` (segment
    index -> {emotion, score, reason}, from
    ``emotions.detect_emotion_moments``) is fused the same way
    AFTER the visual fusion, via
    ``virality.apply_emotions_to_highlights`` — a moment with a
    strong feeling in it (any of the 60 detected feelings) lifts
    its clip's score so it surfaces first in the "Best first"
    sort. When it is None/empty the
    picks keep exactly their pre-emotion scores."""
    if not segments or not any(str(s.get("text") or "").strip() for s in segments):
        return [], "none", None

    def _with_visual(got: list[dict]) -> list[dict]:
        if visual_scores:
            got = virality_mod.apply_visual_to_highlights(
                got, segments, visual_scores, visual_reasons)
        if segment_emotions:
            got = virality_mod.apply_emotions_to_highlights(
                got, segments, segment_emotions)
        return got

    last_error: str | None = None
    provider = get_provider()
    if provider.configured():
        try:
            got = provider.suggest_highlights(segments, duration_sec, max_clips, max_clip_sec)
            got = validate_highlights(
                _snap_to_boundaries(got, segments), duration_sec, max_clips, max_clip_sec)
            got = filter_low_quality(got, segments)
            if got:
                return _with_visual(got), "ai", None
            # An empty-but-successful AI reply must NOT short-circuit
            # to zero clips: the model may legitimately find nothing
            # worth picking (a 15s intro-only video; the new
            # gemini-3.5-flash-lite follows the prompt's reject rules
            # strictly and returns [] there, where the old model
            # usually returned a clip). Fall through to the next
            # provider and ultimately the local rule picker, so a
            # transcript never ends with zero highlights.
            last_error = "The AI service returned no usable highlights."
        except ValueError as e:
            last_error = str(e)
    openrouter = OpenRouterProvider()
    if openrouter.configured():
        try:
            got = openrouter.suggest_highlights(segments, duration_sec, max_clips, max_clip_sec)
            got = validate_highlights(
                _snap_to_boundaries(got, segments), duration_sec, max_clips, max_clip_sec)
            got = filter_low_quality(got, segments)
            if got:
                return _with_visual(got), "openrouter", None
            last_error = "The fallback AI service returned no usable highlights."
        except ValueError as e:
            last_error = str(e)
    try:
        from . import custom_ai as custom_mod

        customs = custom_mod.enabled_providers_with_keys()
    except Exception:  # noqa: BLE001 - a broken custom store must not kill analysis
        customs = []
    for entry in customs:
        try:
            custom = CustomAIProvider(
                entry.get("name") or "custom",
                entry.get("base_url") or "",
                entry.get("model") or "",
                entry.get("api_key") or "",
            )
            got = custom.suggest_highlights(segments, duration_sec, max_clips, max_clip_sec)
            got = validate_highlights(
                _snap_to_boundaries(got, segments), duration_sec, max_clips, max_clip_sec)
            got = filter_low_quality(got, segments)
            if got:
                return _with_visual(got), f"custom:{entry.get('name') or 'custom'}", None
            last_error = f"Custom provider '{entry.get('name') or 'custom'}' returned no usable highlights."
        except ValueError as e:
            last_error = str(e)
    local = local_highlights(segments, duration_sec, max_clips, max_clip_sec)
    if local:
        return _with_visual(local), "local", (
            "The AI service was busy, so these clips were picked by a simple on-device rule — "
            "change the selection freely."
        )
    return [], "none", last_error

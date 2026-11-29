# Public API — registration snippets for the coordinator

The Public API module (`backend/app/api_v1.py`) is complete but NOT
wired in yet: `backend/app/main.py` and `backend/app/flags.py` were
not edited (per the step instructions). Apply the three snippets
below exactly, then run `backend/tests/test_public_api.py` (it mounts
the router the same way and must still pass 82/82) plus the full
regression serially.

## 1. `backend/app/flags.py` — register the flag

The module works without this (it reads/writes the shared flags
store directly), but registration makes the flag a first-class
kill switch in the admin flags page.

```python
# FLAGS tuple — add at the end:
FLAGS = ("uploads", "analysis", "rendering", "publishing", "signups",
         "virality", "word_captions", "clip_cleaning", "youtube_autopost",
         "instagram_autopost", "facebook_autopost", "tiktok_autopost",
         "scheduler", "translation", "broll", "phone_verification",
         "public_api_enabled")

# FLAG_DEFAULTS — the Public API ships OFF:
FLAG_DEFAULTS = {"phone_verification": False, "public_api_enabled": False}

# FLAG_MESSAGES — add:
    "public_api_enabled": "The Public API is turned off by the admin.",
```

Note: `api_v1.set_public_api_enabled()` writes the flag through
`flags_mod.set_flags()` when the flag is registered, and directly
into `feature_flags.json` when it is not — both paths write the
same file, so no state is lost either way.

## 2. `backend/app/main.py` — mount the router

Next to the other router includes (after the `live_watch_mod` /
`brandkit_mod` includes, near line 224-229):

```python
from . import api_v1 as api_v1_mod
...
app.include_router(api_v1_mod.router)
```

This mounts all 39 routes: 19 under `/v1`, 3 public/developer
endpoints (`/api/public-api/status`, `/api/public-api/pricing`,
`/api/developers/openapi.json`), 13 customer endpoints under
`/api/me/api-*`, and 8 admin endpoints under
`/api/admin/public-api/*`. The router is self-contained (it
re-implements the identity/admin gates from main.py's rules so
there is no import cycle).

## 3. `backend/app/main.py` — disable internal docs in production

This codebase had NO production detection before this step (no
`ENVIRONMENT` / `SHORTSAGE_ENV` read anywhere). The rule, defined
in `api_v1.is_production()`: production <=> the `SHORTSAGE_ENV`
(or `ENVIRONMENT`) env var is `production` / `prod`. Wire it into
the FastAPI constructor (line ~206):

```python
import os
from . import api_v1 as api_v1_mod
_PROD = api_v1_mod.is_production()

app = FastAPI(
    title=f"{APP_NAME} API",
    version=VERSION,
    docs_url=None if _PROD else "/docs",
    redoc_url=None if _PROD else "/redoc",
    openapi_url=None if _PROD else "/openapi.json",
)
```

In production the public schema is served instead from
`GET /api/developers/openapi.json` (in the router) and rendered by
`/developers` with no third-party scripts. Set `SHORTSAGE_ENV=production`
in the production environment (Render/Vercel host) when deploying.

## 4. What NOT to do

- Do NOT add any manual admin credit-adding system. API minutes
  are bought self-serve by the customer (Business plan / top-up
  packs through the payment flow). The admin only controls keys.
- Do NOT hardcode any API price. Pricing lives in the
  `public_api.json` store, set from `/handrika/public-api`, and is
  shown to customers only once set.
- Do NOT change the render watermark default: API renders pass
  `watermark_plan_slug="starter"` to force the ShortSage mark ON
  for Business renders; the app render path is untouched (default
  `None` = old behaviour).

## Files in this step

- `backend/app/api_v1.py` (new, ~1300 lines) — store, keys,
  rate limit, idempotency, analytics, wallet, webhooks, pricing,
  watermark preference, all routes.
- `backend/app/render.py` (surgical edit only) —
  `trigger_render(..., watermark_plan_slug=None)` threaded through
  the job spec to `render_clip(..., watermark_plan_slug=None)`,
  used ONLY for the watermark decision. Default `None` = exactly
  the old behaviour.
- `backend/tests/test_public_api.py` (new) — 82 checks, real
  server on port 8104.
- `docs/public-api-integration.md` — the integration guide.
- `docs/public-api/examples/curl.sh|python.py|node.mjs` — working
  examples, each run against the real API by the test suite.
- `frontend/src/lib/api.ts` — Public API client helpers (appended).
- `frontend/src/app/developers/page.tsx` — docs / coming-soon.
- `frontend/src/app/developers/test/page.tsx` — test client.
- `frontend/src/app/dashboard/api/page.tsx` — Business wallet +
  analytics (404 for everyone else).
- `frontend/src/app/dashboard/api/keys/page.tsx` — self-serve key
  + webhook + watermark management (404 for everyone else).
- `frontend/src/app/handrika/public-api/page.tsx` — admin control.
- `frontend/src/components/DashboardNav.tsx` — "API access" item
  only for Business API buyers.
- `frontend/src/components/AdminShell.tsx` — `public-api` nav key
  + item.
- `frontend/src/components/Footer.tsx` — Developers link.

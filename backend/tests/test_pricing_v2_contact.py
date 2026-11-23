"""Pricing v2 + contact-form tests for ShortSage (stdlib only —
run with the backend venv).

Starts a fresh uvicorn on port 8177 with ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, plus
SHORTSAGE_PLANS_FILE pointed at a temp copy of the live plans.json —
so the live backend/data/ is never touched (hash guard: the live
plans.json and rate_limits.json are byte-identical before and after,
and no live contact_submissions.json is created).

Covers:
  (a) plan config: names Free/Creator/Studio Pro/Business with slugs
      unchanged; Creator 79900 paise / 1200 cents, Studio Pro 250000 /
      3000, Free 0/0; yearly totals are the STORED values (Creator
      766800/12000, Studio Pro 2398800/30000 — NOT exactly 10x
      monthly); the Save% badge is derived per currency from the real
      prices (INR 20%, USD 17%); pricing_mode contact only on
      Business; is_popular only on Studio Pro; quality values
      UNCHANGED (2160x3840 stays — the 4K capability stays, only the
      "4K" display text is gone);
  (b) is_popular is exclusive: PATCHing Creator is_popular
      clears Studio Pro, and vice versa;
  (c) POST /api/contact: valid -> 201 status "new", plan_interest
      normalised to the plan name; bad email / short message /
      missing name -> 422; admin list + mark-as-replied (401
      without admin, 404 for an unknown id);
  (d) contact rate limit: 5/hour per IP — the 6th POST -> 429;
  (e) payment orders for a "contact" plan are refused 422
      (server-side guard, before any gateway work).

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_pricing_v2_contact.py
"""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

PORTS = (8177, 18177, 28177, 38177)
BASE = ["http://127.0.0.1:8177"]
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): populated by admin_login() once the
# server is up — the session cookie is sent as a Cookie header, never
# as X-Admin-Token (that header path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password. The server
    writes it to SHORTSAGE_ADMIN_DATA_DIR on first start."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN.
    The token is never in the login body — it arrives only as
    Set-Cookie. Returns True on 200."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE[0] + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False
USER = "pricing-v2-buyer@shortsage.test"
USER_HDR = {"X-User-Email": USER}

# Every data-dir override the backend honours -> the temp dir, so no
# suite write can ever land in the live backend/data/.
_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_CONTACT_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_OFFERS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_UPLOADS_DIR",
]

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "<missing>"


def contact_body(**overrides) -> dict:
    body = {
        "name": "Test Agency",
        "email": "agency@example.com",
        "company": "Test Channel",
        "plan_interest": "business",
        "minutes_per_month": 1500,
        "message": "We make 40 videos a month and want custom pricing, please.",
    }
    body.update(overrides)
    return body


def main() -> int:
    live_plans = ROOT / "data" / "plans.json"
    live_limits = ROOT / "data" / "rate_limits.json"
    live_contact = ROOT / "data" / "contact_submissions.json"
    live_plans_before = sha256(live_plans)
    live_limits_before = sha256(live_limits)

    tmpdir = Path(tempfile.mkdtemp(prefix="pricing_v2_contact_"))
    shutil.copyfile(live_plans, tmpdir / "plans.json")

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")

    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # Blank the Supabase keys in the test server (same as
    # test_phase6): with no keys configured, the X-User-Email
    # local-dev fallback works and the order endpoint can be
    # exercised without a real Supabase sign-in.
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)
    env["SHORTSAGE_PLANS_FILE"] = str(tmpdir / "plans.json")

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        for port in PORTS:
            BASE[0] = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=ROOT, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True,
            )
            ok = False
            for _ in range(60):
                if proc.poll() is not None:
                    break
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200:
                        ok = True
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            if ok:
                print(f"(test server on :{port}, temp data dir {tmpdir})")
                break
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
            proc = None
        if proc is None:
            print("FAIL: could not start our own test server (all ports busy)")
            return 1

        if not admin_login():
            print("FAIL: admin cookie login failed")
            return 1
        # --- (a) plan config -------------------------------------------
        print("== (a) plan config ==")
        status, text = req("GET", "/api/plans")
        plans = body_json(text)
        by_slug = {p.get("slug"): p for p in plans if isinstance(p, dict)}
        check("GET /api/plans 200 with the 4 plans, slugs unchanged",
              status == 200 and set(by_slug) == {"starter", "creator", "studio-pro", "enterprise"},
              f"{status} slugs={sorted(by_slug)}")
        check("names are Free / Creator / Studio Pro / Business",
              by_slug.get("starter", {}).get("name") == "Free"
              and by_slug.get("creator", {}).get("name") == "Creator"
              and by_slug.get("studio-pro", {}).get("name") == "Studio Pro"
              and by_slug.get("enterprise", {}).get("name") == "Business",
              str({s: p.get("name") for s, p in by_slug.items()}))
        check("Creator 79900 paise, Studio Pro 250000, Free 0 (INR view)",
              by_slug.get("creator", {}).get("price_monthly_inr_paise") == 79900
              and by_slug.get("studio-pro", {}).get("price_monthly_inr_paise") == 250000
              and by_slug.get("starter", {}).get("price_monthly_inr_paise") == 0,
              str({s: p.get("price_monthly_inr_paise") for s, p in by_slug.items()}))
        check("public endpoint is strict-currency: USD fields are nulled in the INR view",
              all(p.get("price_monthly_usd_cents") is None for p in by_slug.values()),
              str({s: p.get("price_monthly_usd_cents") for s, p in by_slug.items()}))
        status, text = req("GET", "/api/plans?country=US")
        usd_plans = body_json(text)
        usd_by_slug = {p.get("slug"): p for p in usd_plans if isinstance(p, dict)}
        check("Creator 1200 cents, Studio Pro 3000, Free 0 (USD view, ?country=US)",
              status == 200
              and usd_by_slug.get("creator", {}).get("price_monthly_usd_cents") == 1200
              and usd_by_slug.get("studio-pro", {}).get("price_monthly_usd_cents") == 3000
              and usd_by_slug.get("starter", {}).get("price_monthly_usd_cents") == 0,
              str({s: p.get("price_monthly_usd_cents") for s, p in usd_by_slug.items()}))
        check("public endpoint is strict-currency: INR fields are nulled in the USD view",
              all(p.get("price_monthly_inr_paise") is None for p in usd_by_slug.values()),
              str({s: p.get("price_monthly_inr_paise") for s, p in usd_by_slug.items()}))
        check("yearly_discount_pct (auto discount) is 16.6667 on every plan",
              all(p.get("yearly_discount_pct") == 16.6667 for p in by_slug.values()),
              str({s: p.get("yearly_discount_pct") for s, p in by_slug.items()}))
        check("yearly totals are the stored values (INR: Creator 7668, Studio Pro 23988 — NOT 10x monthly)",
              by_slug.get("creator", {}).get("yearly_total_inr") == 7668
              and by_slug.get("studio-pro", {}).get("yearly_total_inr") == 23988,
              str({s: p.get("yearly_total_inr") for s, p in by_slug.items()}))
        check("yearly totals in the USD view (Creator 120, Studio Pro 300)",
              usd_by_slug.get("creator", {}).get("yearly_total_usd") == 120
              and usd_by_slug.get("studio-pro", {}).get("yearly_total_usd") == 300,
              str({s: p.get("yearly_total_usd") for s, p in usd_by_slug.items()}))
        check("Save% badge is derived per currency (INR 20, USD 17)",
              by_slug.get("creator", {}).get("save_pct_inr") == 20
              and by_slug.get("studio-pro", {}).get("save_pct_inr") == 20
              and usd_by_slug.get("creator", {}).get("save_pct_usd") == 17
              and usd_by_slug.get("studio-pro", {}).get("save_pct_usd") == 17,
              str({s: (p.get("save_pct_inr"), p.get("save_pct_usd")) for s, p in by_slug.items()}))
        check("Business (contact) prices are nulled in the public plans endpoint",
              by_slug.get("enterprise", {}).get("price_monthly_inr_paise") is None
              and by_slug.get("enterprise", {}).get("price_monthly_usd_cents") is None
              and by_slug.get("enterprise", {}).get("price_yearly_total_inr_paise") is None
              and by_slug.get("enterprise", {}).get("price_yearly_total_usd_cents") is None
              and by_slug.get("enterprise", {}).get("yearly_total_inr") is None
              and by_slug.get("enterprise", {}).get("yearly_total_usd") is None,
              str(by_slug.get("enterprise", {})))
        check("pricing_mode: contact only on Business, fixed elsewhere",
              by_slug.get("enterprise", {}).get("pricing_mode") == "contact"
              and all(p.get("pricing_mode") == "fixed" for s, p in by_slug.items() if s != "enterprise"),
              str({s: p.get("pricing_mode") for s, p in by_slug.items()}))
        check("is_popular only on Studio Pro",
              by_slug.get("studio-pro", {}).get("is_popular") is True
              and all(p.get("is_popular") is not True for s, p in by_slug.items() if s != "studio-pro"),
              str({s: p.get("is_popular") for s, p in by_slug.items()}))
        check("quality values unchanged (2160x3840 stays on Pro/Business)",
              by_slug.get("studio-pro", {}).get("quality") == "2160x3840"
              and by_slug.get("enterprise", {}).get("quality") == "2160x3840"
              and by_slug.get("starter", {}).get("quality") == "720x1280"
              and by_slug.get("creator", {}).get("quality") == "1080x1920",
              str({s: p.get("quality") for s, p in by_slug.items()}))
        check("no literal 4K text in any plan's features",
              all("4K" not in " ".join(p.get("features") or []) for p in by_slug.values()),
              str({s: p.get("features") for s, p in by_slug.items()}))
        # The admin endpoint also shows Business with no prices — a
        # contact plan has no list price anywhere (no anchor prices
        # are stored for it); only pricing_mode "contact" marks it.
        status, text = req("GET", "/api/admin/plans", headers=ADMIN)
        admin_plans = json.loads(text) if status == 200 else []
        admin_biz = next((p for p in admin_plans if p.get("slug") == "enterprise"), {})
        check("admin plans endpoint shows Business with no prices (contact plan)",
              status == 200 and admin_biz.get("price_monthly_inr_paise") is None
              and admin_biz.get("price_monthly_usd_cents") is None
              and admin_biz.get("pricing_mode") == "contact",
              f"{status} {admin_biz}")

        # --- (b) is_popular is exclusive ------------------------------
        # The stored field is is_popular; most_popular is accepted on
        # input as an alias, so the PATCH below still sends it.
        print("== (b) is_popular exclusivity ==")
        status, text = req("PATCH", "/api/admin/plans/creator", {"most_popular": True}, headers=ADMIN)
        updated = body_json(text)
        check("PATCH creator most_popular (alias) -> 200, creator is_popular",
              status == 200 and updated.get("is_popular") is True, f"{status} {text[:200]}")
        status, text = req("GET", "/api/plans")
        by_slug = {p.get("slug"): p for p in body_json(text) if isinstance(p, dict)}
        check("Studio Pro lost is_popular when Creator gained it",
              by_slug.get("studio-pro", {}).get("is_popular") is not True
              and by_slug.get("creator", {}).get("is_popular") is True,
              str({s: p.get("is_popular") for s, p in by_slug.items()}))
        status, _ = req("PATCH", "/api/admin/plans/studio-pro", {"most_popular": True}, headers=ADMIN)
        check("restore: PATCH studio-pro most_popular -> 200", status == 200, f"{status}")
        status, text = req("GET", "/api/plans")
        by_slug = {p.get("slug"): p for p in body_json(text) if isinstance(p, dict)}
        check("restore: Studio Pro popular again, Creator not",
              by_slug.get("studio-pro", {}).get("is_popular") is True
              and by_slug.get("creator", {}).get("is_popular") is not True,
              str({s: p.get("is_popular") for s, p in by_slug.items()}))
        status, text = req("PATCH", "/api/admin/plans/enterprise", {"pricing_mode": "fixed"}, headers=ADMIN)
        check("pricing_mode is PATCHable (enterprise -> fixed, 200)",
              status == 200 and body_json(text).get("pricing_mode") == "fixed", f"{status} {text[:200]}")
        status, _ = req("PATCH", "/api/admin/plans/enterprise", {"pricing_mode": "contact"}, headers=ADMIN)
        check("restore: enterprise pricing_mode back to contact", status == 200, f"{status}")

        # --- (c) contact form -------------------------------------------
        print("== (c) contact form ==")
        status, _ = req("GET", "/api/admin/contact")
        check("admin contact list without admin -> 401", status == 401, f"{status}")
        status, text = req("POST", "/api/contact", body=contact_body())
        sub = body_json(text)
        check("POST /api/contact valid -> 201, status new",
              status == 201 and sub.get("status") == "new", f"{status} {text[:200]}")
        sub_id = sub.get("id", "")
        check("plan_interest normalised to the plan name (Business)",
              sub.get("plan_interest") == "Business", str(sub.get("plan_interest")))
        check("submission stored in the temp dir",
              (tmpdir / "contact_submissions.json").exists(), "no temp contact_submissions.json")
        status, text = req("POST", "/api/contact", body=contact_body(email="not-an-email"))
        check("bad email -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("POST", "/api/contact", body=contact_body(message="too short"))
        check("short message -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("POST", "/api/contact", body=contact_body(name=""))
        check("missing name -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("GET", "/api/admin/contact", headers=ADMIN)
        rows = body_json(text)
        check("admin contact list -> 200 and contains the submission",
              status == 200 and isinstance(rows, list) and any(r.get("id") == sub_id for r in rows),
              f"{status} {text[:200]}")
        status, text = req("PATCH", "/api/admin/contact/does-not-exist", headers=ADMIN)
        check("mark replied unknown id -> 404", status == 404, f"{status} {text[:200]}")
        status, text = req("PATCH", f"/api/admin/contact/{sub_id}", headers=ADMIN)
        check("mark replied -> 200, status replied",
              status == 200 and body_json(text).get("status") == "replied", f"{status} {text[:200]}")

        # --- (d) contact rate limit: 5/hour ------------------------------
        # Requests so far on this IP: 1 valid + 3 invalid = 4.
        print("== (d) contact rate limit ==")
        status, _ = req("POST", "/api/contact", body=contact_body(name="Fifth Sender"))
        check("5th contact POST in the hour -> 201", status == 201, f"{status}")
        status, text = req("POST", "/api/contact", body=contact_body(name="Sixth Sender"))
        check("6th contact POST in the hour -> 429",
              status == 429, f"{status} {text[:200]}")

        # --- (e) payment guard for contact plans ------------------------
        print("== (e) contact-plan order guard ==")
        status, text = req("POST", "/api/payments/order",
                           body={"gateway": "razorpay", "plan_slug": "enterprise", "billing": "monthly"},
                           headers=USER_HDR)
        check("order for Business (contact plan) -> 422 naming the contact form",
              status == 422 and "contact form" in text, f"{status} {text[:200]}")

        # --- live-file hash guard ----------------------------------------
        print("== live-file hash guard ==")
        check("live plans.json byte-identical after the run",
              sha256(live_plans) == live_plans_before)
        check("live rate_limits.json byte-identical after the run",
              sha256(live_limits) == live_limits_before)
        check("no live contact_submissions.json was created",
              not live_contact.exists())
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
        try:
            log_f.close()
        except Exception:
            pass

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    sys.exit(main())

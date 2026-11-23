#!/usr/bin/env python3
"""Screenshot the admin Cost test page at 360/768/1280px.

Starts a scratch backend on :8123 pointed at a data dir that
already has measured jobs (e.g. /tmp/bench_10min from a
run_benchmark.py run), serves the frontend build on :3100, logs
in as the test admin, and screenshots /handrika/cost-test at the
three widths.

Usage:
    python screenshot_cost_test.py --data-dir /tmp/bench_10min
        --frontend-dir ~/workspace/shortwave/frontend
    (the frontend must already be built with
     NEXT_PUBLIC_API_URL=http://127.0.0.1:8123)

Output: ~/workspace/.tmp/benchmark-shots/cost-test-{360,768,1280}.png
"""
import argparse
import json
import os
import subprocess
import sys
import time

REPO = os.path.expanduser("~/workspace/shortwave")
BACKEND = os.path.join(REPO, "backend")
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_CONTACT_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_OFFERS_DATA_DIR",
    "SHORTSAGE_PAGES_DATA_DIR", "SHORTSAGE_PAYMENTS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RAZORPAY_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR", "SHORTSAGE_TURNSTILE_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USER_WATERMARK_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True, help="Backend data dir with measured jobs.")
    ap.add_argument("--frontend-dir", default=os.path.join(REPO, "frontend"))
    ap.add_argument("--backend-port", type=int, default=8123)
    ap.add_argument("--frontend-port", type=int, default=3000)
    ap.add_argument("--out-dir", default=os.path.expanduser("~/.tmp/benchmark-shots"))
    # Cost inputs shown on the page (Hostinger KVM 2 ~Rs 950/mo; the
    # local tiny transcription model has no per-minute AI charge).
    ap.add_argument("--server-cost", type=float, default=950)
    ap.add_argument("--ai-cost", type=float, default=0)
    ap.add_argument("--currency", default="INR")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    env = dict(os.environ, ADMIN_TOKEN="test123", SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = args.data_dir
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(args.data_dir, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = args.data_dir

    backend = subprocess.Popen(
        [os.path.join(BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", str(args.backend_port), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    frontend = subprocess.Popen(
        ["npx", "next", "start", "-p", str(args.frontend_port)],
        cwd=args.frontend_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        from playwright.sync_api import sync_playwright
        import urllib.request
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{args.backend_port}/api/health", timeout=2)
                urllib.request.urlopen(f"http://127.0.0.1:{args.frontend_port}/handrika/login", timeout=2)
                break
            except Exception:
                time.sleep(1)
        # Set the cost inputs through the API first, so the page
        # shows a real cost per minute and plan comparison.
        data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
        login_req = urllib.request.Request(
            f"http://127.0.0.1:{args.backend_port}/api/admin/login", data=data, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(login_req, timeout=10) as resp:
            cookie = next((v for k, v in resp.headers.items()
                           if k.lower() == "set-cookie"), "").split(";", 1)[0]
        settings = json.dumps({"monthly_server_cost": args.server_cost,
                               "monthly_ai_cost": args.ai_cost,
                               "cost_currency": args.currency}).encode()
        patch_req = urllib.request.Request(
            f"http://127.0.0.1:{args.backend_port}/api/admin/cost-test/settings",
            data=settings, method="PATCH",
            headers={"Content-Type": "application/json", "Cookie": cookie})
        with urllib.request.urlopen(patch_req, timeout=10) as resp:
            print("cost settings:", resp.status, resp.read().decode()[:200])
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{args.frontend_port}/handrika/login")
            page.fill("#admin-email", ADMIN_EMAIL)
            page.fill("#admin-password", ADMIN_PASSWORD)
            page.click("button[type=submit]")
            page.wait_for_url(f"**/handrika", timeout=20000)
            page.goto(f"http://127.0.0.1:{args.frontend_port}/handrika/cost-test")
            page.wait_for_selector("text=Cost test", timeout=20000)
            page.wait_for_timeout(1500)
            for width in (360, 768, 1280):
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_timeout(800)
                out = os.path.join(args.out_dir, f"cost-test-{width}.png")
                page.screenshot(path=out, full_page=True)
                print(f"saved {out}")
            browser.close()
    finally:
        frontend.terminate()
        backend.terminate()
        try:
            frontend.wait(timeout=10)
        except subprocess.TimeoutExpired:
            frontend.kill()
        try:
            backend.wait(timeout=10)
        except subprocess.TimeoutExpired:
            backend.kill()


if __name__ == "__main__":
    main()

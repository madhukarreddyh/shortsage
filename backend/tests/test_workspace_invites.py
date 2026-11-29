"""Phase 7 team-workspaces tests: invites — create/list/accept/resend/
revoke, email match, expiry, seat race, resend rule (spec §1.3, §1.4,
§6). Resend rule (decided 2026-11-26): pending + unexpired resend
keeps the SAME token/link; accepted/expired resend mints a FRESH
token (old link dead); revoked resend stays 409.

Own uvicorn on :8172 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches
the live backend/data/ files or the live dev servers).

The raw invite token exists only in the emailed link (and, for the
tests, in the return value of the internal create_invite()). The
HTTP create response never carries it, so accept tests create the
invite in-process and accept it over HTTP.

Run: python3 tests/test_workspace_invites.py   (from backend/)
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8172
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

OWNER = "inv-owner@test.com"
ED = "inv-editor@test.com"

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"  FAIL {name} :: {detail[:400]}")


def req(method, path, body=None, email=None, headers=None):
    r = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port} " in line or f":{port}\t" in line:
            parts = line.split()
            pid = None
            for p in parts:
                if p.startswith("pid="):
                    pid = p.split("=", 1)[1].strip(",")
            if pid:
                subprocess.run(["kill", pid], capture_output=True, timeout=10)


def reset_limits():
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def admin_login():
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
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


DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_BRANDKIT_DATA_DIR",
    "SHORTSAGE_CAPTIONS_DATA_DIR", "SHORTSAGE_CONNECTIONS_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RECOVERY_PIN_DATA_DIR", "SHORTSAGE_REFERRALS_DATA_DIR",
    "SHORTSAGE_SIGNED_URLS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_WORKSPACES_DATA_DIR",
    "SHORTSAGE_YOUTUBE_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-ws-inv-"))
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["APP_URL"] = BASE
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})

    from app import admin_auth as aa  # noqa: E402
    from app import auth_methods as auth_methods_mod  # noqa: E402
    from app import subscriptions as subs  # noqa: E402
    from app import workspaces as w  # noqa: E402

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    auth_methods_mod.update_methods(email_verification_enabled=False)
    subs.set_plan(OWNER, "studio-pro")

    kill_stale_server(PORT)
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=open(tmp / "uvicorn.log", "w", encoding="utf-8"),
        stderr=subprocess.STDOUT, text=True)
    try:
        ok = False
        for _ in range(60):
            if proc.poll() is not None:
                break
            try:
                status, _ = req("GET", "/api/health")
                if status == 200 and admin_login():
                    ok = True
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if not ok:
            print("FAIL: could not start test server")
            return 1

        # --- setup: one team workspace
        code, ws = req("POST", "/api/workspaces", {"name": "Invite Team"}, email=OWNER)
        assert code == 201, ws
        ws_id = ws["id"]

        # --- (a) create + list over HTTP
        print("== (a) invite create/list ==")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": ED, "role": "editor", "can_post_social": True}, email=OWNER)
        check("create invite 201, no token in the response",
              code == 201 and "token" not in json.dumps(body.get("invite", {}))
              and body.get("invite", {}).get("email") == ED
              and body.get("invite", {}).get("role") == "editor"
              and body.get("invite", {}).get("can_post_social") is True
              and body.get("invite", {}).get("seats_remaining") == 4,
              f"{code} {body}")
        check("create invite reports email_sent false (no SMTP in test env)",
              code == 201 and body.get("email_sent") is False
              and body.get("smtp_configured") is False, f"{code} {body}")
        inv_id = body.get("invite", {}).get("id")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": ED, "role": "editor"}, email=OWNER)
        check("duplicate pending invite is 409 INVITE_ALREADY_PENDING",
              code == 409 and "INVITE_ALREADY_PENDING" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": "bad", "role": "editor"}, email=OWNER)
        check("bad email is 422", code == 422, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": "n@test.com", "role": "owner"}, email=OWNER)
        check("role owner is 422 CANNOT_INVITE_OWNER",
              code == 422 and "CANNOT_INVITE_OWNER" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": OWNER, "role": "editor"}, email=OWNER)
        check("inviting the owner person is 409 ALREADY_MEMBER",
              code == 409 and "ALREADY_MEMBER" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/invites", email=OWNER)
        check("list pending invites shows it",
              code == 200 and len(body.get("invites", [])) == 1
              and "token" not in json.dumps(body), f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/invites", email=ED)
        check("non-member cannot list invites (404)", code == 404, f"{code} {body}")
        # Revoke the HTTP-created invite: its raw token was never
        # returned, so section (b) starts clean for in-process invites.
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{inv_id}/revoke",
                         {}, email=OWNER)
        check("revoke the section-(a) invite", code == 200, f"{code} {body}")
        reset_limits()

        # --- (b) accept: wrong email, unknown token, verbatim posting flag
        print("== (b) invite accept ==")
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": "no-such-token"}, email=ED)
        check("unknown token is 404", code == 404, f"{code} {body}")
        _pub, raw = w.create_invite(ws_id, "mismatch@test.com", "viewer", False, OWNER)
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw}, email=ED)
        check("accept with the wrong email is 422 EMAIL_MISMATCH",
              code == 422 and "EMAIL_MISMATCH" in str(body.get("detail", "")),
              f"{code} {body}")
        _pub2, raw2 = w.create_invite(ws_id, ED, "editor", True, OWNER)
        store_text = (tmp / "workspace_invites.json").read_text()
        check("raw invite token is never stored in plaintext",
              raw2 not in store_text and "token_enc" in store_text, "token leaked or no enc field")
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw2}, email=ED)
        check("accept succeeds, role editor",
              code == 200 and body.get("role") == "editor", f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OWNER)
        ed_row = next((m for m in body.get("members", []) if m.get("email") == ED), {})
        check("member row copied can_post_social True verbatim",
              ed_row.get("can_post_social") is True, str(ed_row))
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw2}, email=ED)
        check("re-accept is 409 INVITE_ALREADY_USED",
              code == 409 and "INVITE_ALREADY_USED" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": ED, "role": "editor"}, email=OWNER)
        check("inviting an existing member is 409 ALREADY_MEMBER",
              code == 409 and "ALREADY_MEMBER" in str(body.get("detail", "")),
              f"{code} {body}")
        reset_limits()

        # --- (c) expiry (410) via a store edit, then resend + revoke
        print("== (c) expiry, resend, revoke ==")
        _pub3, raw3 = w.create_invite(ws_id, "expire@test.com", "viewer", False, OWNER)
        store = json.loads((tmp / "workspace_invites.json").read_text())
        for inv in store["invites"]:
            if inv["id"] == _pub3["id"]:
                inv["expires_at"] = "2020-01-01T00:00:00+00:00"
        (tmp / "workspace_invites.json").write_text(json.dumps(store))
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw3}, email="expire@test.com")
        check("expired invite is 410 INVITE_EXPIRED",
              code == 410 and "INVITE_EXPIRED" in str(body.get("detail", "")),
              f"{code} {body}")
        _pub4, raw4 = w.create_invite(ws_id, "resend@test.com", "viewer", False, OWNER)
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub4['id']}/resend",
                         {}, email=OWNER)
        check("resend works (same token, same expiry)",
              code == 200 and body.get("invite", {}).get("id") == _pub4["id"]
              and body.get("invite", {}).get("expires_at") == _pub4.get("expires_at"),
              f"{code} {body}")
        found = w.find_invite_by_token(raw4)
        check("the same raw token still resolves after resend",
              found is not None and found.get("id") == _pub4["id"], str(found))
        for _ in range(2):
            code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub4['id']}/resend",
                             {}, email=OWNER)
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub4['id']}/resend",
                         {}, email=OWNER)
        check("4th resend in 24h is 429",
              code == 429, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub4['id']}/revoke",
                         {}, email=OWNER)
        check("revoke works", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw4}, email="resend@test.com")
        check("revoked invite accept is 409 INVITE_ALREADY_USED",
              code == 409 and "INVITE_ALREADY_USED" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub4['id']}/revoke",
                         {}, email=OWNER)
        check("double revoke is 409", code == 409, f"{code} {body}")
        reset_limits()

        # --- (d) seat race: 5 threads, 1 free seat, exactly 1 member
        print("== (d) seat race (5 threads, 1 seat) ==")
        subs.set_plan("race-owner@test.com", "creator")  # 2 seats
        code, rws = req("POST", "/api/workspaces", {"name": "Race"}, email="race-owner@test.com")
        assert code == 201, rws
        race_id = rws["id"]
        results = []
        # Create all five invites SEQUENTIALLY first: the test
        # process and the server share the invite store file, and
        # creating while the server accepts can clobber rows
        # (read-modify-write across processes). The race itself is
        # the five concurrent ACCEPTS, which run only in the server.
        tokens = []
        for i in range(5):
            email = f"race-{i}@test.com"
            _p, raw_tok = w.create_invite(race_id, email, "viewer", False, "race-owner@test.com")
            tokens.append((email, raw_tok))

        def _accept_one(i):
            email, raw_tok = tokens[i]
            code_i, body_i = req("POST", "/api/workspaces/invites/accept",
                                 {"token": raw_tok}, email=email)
            results.append((i, code_i, body_i))

        threads = [threading.Thread(target=_accept_one, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        ok_count = sum(1 for _i, c, _b in results if c == 200)
        full_msg = "This workspace is full. Ask the owner to remove a member or upgrade the plan."
        seat_count = sum(1 for _i, c, _b in results
                         if c == 409 and _b.get("detail") == full_msg)
        check("exactly 1 of 5 concurrent accepts succeeds",
              ok_count == 1, f"results={results}")
        check("the other 4 get 409 SEAT_LIMIT with the exact message",
              seat_count == 4, f"results={results}")
        code, body = req("GET", f"/api/workspaces/{race_id}", email="race-owner@test.com")
        check("race workspace has exactly 2 seats used",
              code == 200 and body.get("seats_used") == 2, f"{code} {body}")
        reset_limits()

        # --- (e) resend rule (decided 2026-11-26): pending -> same
        # token; accepted/expired -> fresh token; revoked -> 409
        print("== (e) resend rule ==")

        def _store_invite(inv_id):
            store = json.loads((tmp / "workspace_invites.json").read_text())
            return next((i for i in store["invites"] if i["id"] == inv_id), None)

        # (e1) pending + unexpired: two resends, same token + expiry
        _pub5, raw5 = w.create_invite(ws_id, "same-link@test.com", "viewer", False, OWNER)
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub5['id']}/resend",
                         {}, email=OWNER)
        check("pending resend 1 is 200", code == 200, f"{code} {body}")
        h1 = _store_invite(_pub5["id"])["token_hash"]
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub5['id']}/resend",
                         {}, email=OWNER)
        inv_after = _store_invite(_pub5["id"])
        check("pending resend 2 keeps the SAME token hash + expiry",
              code == 200 and inv_after["token_hash"] == h1
              and inv_after["expires_at"] == _pub5["expires_at"]
              and inv_after["status"] == "pending"
              and inv_after["resent_count"] == 2, f"{code} {body} {inv_after}")
        found = w.find_invite_by_token(raw5)
        check("the same raw token still resolves after two resends",
              found is not None and found.get("id") == _pub5["id"], str(found))
        reset_limits()

        # (e2) accepted invite: resend mints a FRESH token
        _pub6, raw6 = w.create_invite(ws_id, "accepted-resend@test.com", "viewer", False, OWNER)
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw6}, email="accepted-resend@test.com")
        check("setup: accept the invite first", code == 200, f"{code} {body}")
        old_exp6 = _pub6["expires_at"]
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub6['id']}/resend",
                         {}, email=OWNER)
        inv6 = _store_invite(_pub6["id"])
        new_raw6 = w._decrypt_token(inv6["token_enc"]) if inv6 else ""
        check("accepted resend is 200 (not 409) and mints a fresh token",
              code == 200 and body.get("invite", {}).get("status") == "pending"
              and inv6 is not None and inv6["token_hash"] != w._hash_token(raw6)
              and new_raw6 and new_raw6 != raw6
              and inv6["accepted_at"] is None
              and inv6["expires_at"] > old_exp6, f"{code} {body} {inv6}")
        check("the old link is dead after a fresh mint (accepted case)",
              w.find_invite_by_token(raw6) is None, "old token still resolves")
        check("the new link resolves to the same invite",
              (w.find_invite_by_token(new_raw6) or {}).get("id") == _pub6["id"],
              "new token does not resolve")
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": new_raw6}, email="accepted-resend@test.com")
        check("accepting the fresh link is 409 ALREADY_MEMBER (already joined)",
              code == 409 and "ALREADY_MEMBER" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": "accepted-resend@test.com", "role": "viewer"}, email=OWNER)
        check("re-inviting an existing member is still 409 ALREADY_MEMBER",
              code == 409 and "ALREADY_MEMBER" in str(body.get("detail", "")),
              f"{code} {body}")
        reset_limits()

        # (e3) expired invite: resend mints a FRESH token, new link works
        _pub7, raw7 = w.create_invite(ws_id, "expired-resend@test.com", "viewer", False, OWNER)
        store = json.loads((tmp / "workspace_invites.json").read_text())
        for inv in store["invites"]:
            if inv["id"] == _pub7["id"]:
                inv["expires_at"] = "2020-01-01T00:00:00+00:00"
        (tmp / "workspace_invites.json").write_text(json.dumps(store))
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub7['id']}/resend",
                         {}, email=OWNER)
        inv7 = _store_invite(_pub7["id"])
        new_raw7 = w._decrypt_token(inv7["token_enc"]) if inv7 else ""
        exp7 = datetime.fromisoformat(inv7["expires_at"].replace("Z", "+00:00")) if inv7 else None
        check("expired resend is 200 (not 409) and mints a fresh token",
              code == 200 and body.get("invite", {}).get("status") == "pending"
              and inv7 is not None and inv7["token_hash"] != w._hash_token(raw7)
              and new_raw7 and new_raw7 != raw7
              and exp7 is not None and exp7 > datetime.now(timezone.utc),
              f"{code} {body} {inv7}")
        check("the old link is dead after a fresh mint (expired case)",
              w.find_invite_by_token(raw7) is None, "old token still resolves")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites",
                         {"email": "expired-resend@test.com", "role": "viewer"}, email=OWNER)
        check("a fresh pending invite blocks a duplicate create",
              code == 409 and "INVITE_ALREADY_PENDING" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": new_raw7}, email="expired-resend@test.com")
        check("accepting the fresh link works",
              code == 200 and body.get("role") == "viewer", f"{code} {body}")
        reset_limits()

        # (e4) revoked invite: resend stays blocked, token untouched
        _pub8, raw8 = w.create_invite(ws_id, "revoked-resend@test.com", "viewer", False, OWNER)
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub8['id']}/revoke",
                         {}, email=OWNER)
        check("setup: revoke the invite", code == 200, f"{code} {body}")
        h8 = _store_invite(_pub8["id"])["token_hash"]
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub8['id']}/resend",
                         {}, email=OWNER)
        check("revoked resend stays 409", code == 409, f"{code} {body}")
        check("revoked resend mints nothing (token hash unchanged)",
              _store_invite(_pub8["id"])["token_hash"] == h8, "token hash changed")
        reset_limits()

        # (e5) cross-workspace / cross-user resend is rejected
        code, ws2 = req("POST", "/api/workspaces", {"name": "Second Team"}, email=OWNER)
        assert code == 201, ws2
        ws2_id = ws2["id"]
        _pub9, _raw9 = w.create_invite(ws2_id, "xws@test.com", "viewer", False, OWNER)
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub9['id']}/resend",
                         {}, email=OWNER)
        check("resend under the wrong workspace is 404",
              code == 404, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub5['id']}/resend",
                         {}, email=ED)
        check("editor member cannot resend (403)", code == 403, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/invites/{_pub5['id']}/resend",
                         {}, email="stranger@test.com")
        check("non-member resend is 404", code == 404, f"{code} {body}")
        reset_limits()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            pass

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("failures:", failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

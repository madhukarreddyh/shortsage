"""ShortSage admin page manager tests — the admin adds, edits, hides
and deletes public pages from /handrika/pages; the public site renders
them at /<slug>. Reserved slugs and bad input are refused; hidden
pages 404 publicly but stay visible to the admin."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8147
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone).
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
    """Log in as the test admin; carry the session cookie in ADMIN."""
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

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    """Kill any leftover listener on the test port (a previous run's
    uvicorn that did not die would make this run's server fail to bind
    and the checks would silently hit the OLD server)."""
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port}" not in line or "pid=" not in line:
            continue
        try:
            pid = int(line.split("pid=")[1].split(",")[0])
            os.kill(pid, 15)
        except Exception:
            pass
    time.sleep(1)


def main():
    global passed, failed
    print("== unit: pages module ==")
    from pathlib import Path as _Path
    from app import pages as pg_mod
    with tempfile.TemporaryDirectory() as td:
        pg_mod.PAGES_FILE = _Path(td) / "custom_pages.json"
        check("unit-list-empty", pg_mod.list_pages() == [])
        check("unit-get-unknown-none", pg_mod.get_page("nope") is None)
        page = pg_mod.create_page("about-us", "About Us", "# About\n\nWe make shorts.")
        check("unit-create", page["slug"] == "about-us" and page["visible"] is True, str(page))
        check("unit-get", pg_mod.get_page("about-us")["title"] == "About Us")
        check("unit-public-list", pg_mod.list_public_pages() == [{"slug": "about-us", "title": "About Us"}])
        try:
            pg_mod.create_page("about-us", "Dup", "x")
            check("unit-duplicate-raises", False, "no error raised")
        except FileExistsError:
            check("unit-duplicate-raises", True)
        for bad_slug in ("Bad Slug", "has space", "a" * 61, "under_score", ""):
            try:
                pg_mod.create_page(bad_slug, "T", "x")
                check(f"unit-bad-slug-{bad_slug!r}", False, "no error raised")
            except ValueError:
                check(f"unit-bad-slug-{bad_slug!r}", True)
        for reserved in ("privacy", "terms", "dashboard", "handrika", "api", "login"):
            try:
                pg_mod.create_page(reserved, "T", "x")
                check(f"unit-reserved-{reserved}", False, "no error raised")
            except ValueError:
                check(f"unit-reserved-{reserved}", True)
        try:
            pg_mod.create_page("ok-slug", "", "x")
            check("unit-empty-title", False, "no error raised")
        except ValueError:
            check("unit-empty-title", True)
        try:
            pg_mod.create_page("ok-slug", "T", "   ")
            check("unit-empty-content", False, "no error raised")
        except ValueError:
            check("unit-empty-content", True)
        updated = pg_mod.update_page("about-us", title="About ShortSage", visible=False)
        check("unit-update", updated["title"] == "About ShortSage" and updated["visible"] is False, str(updated))
        check("unit-public-excludes-hidden", pg_mod.list_public_pages() == [])
        check("unit-admin-still-lists-hidden", len(pg_mod.list_pages()) == 1)
        try:
            pg_mod.update_page("ghost", title="x")
            check("unit-update-unknown", False, "no error raised")
        except KeyError:
            check("unit-update-unknown", True)
        pg_mod.delete_page("about-us")
        check("unit-delete", pg_mod.get_page("about-us") is None)
        try:
            pg_mod.delete_page("about-us")
            check("unit-delete-unknown", False, "no error raised")
        except KeyError:
            check("unit-delete-unknown", True)
        norm = pg_mod.create_page("MiXeD-CaSe", "Mixed", "x")
        check("unit-slug-normalized-lowercase", norm["slug"] == "mixed-case", str(norm))
        pg_mod.delete_page("mixed-case")
        check("unit-slug-normalized-cleaned", pg_mod.list_pages() == [])

    print("== api: fresh server on :8147 ==")
    kill_stale_server(PORT)
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ)
        env["ADMIN_TOKEN"] = ADMIN_TOKEN
        env["SUPABASE_URL"] = ""
        env["SUPABASE_ANON_KEY"] = ""
        env["SUPABASE_SERVICE_KEY"] = ""
        env["SHORTSAGE_PAGES_DATA_DIR"] = td
        env["SHORTSAGE_ANTICHEAT_DATA_DIR"] = td
        env["SHORTSAGE_ADMIN_DATA_DIR"] = td
        env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(PORT)],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 60
            up = False
            while time.time() < deadline:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    up = True
                    break
                time.sleep(1)
            check("api-health", up)
            check("admin-login-cookie", admin_login())
            code, body = req("GET", "/api/pages")
            check("api-public-list-empty", code == 200 and body.get("pages") == [], f"{code} {body}")
            code, body = req("GET", "/api/pages/nope")
            check("api-public-unknown-404", code == 404, f"{code} {body}")
            code, body = req("GET", "/api/admin/pages")
            check("api-admin-list-no-token-401", code == 401, f"{code} {body}")
            code, body = req("GET", "/api/admin/pages", headers={"X-Admin-Token": "wrong"})
            check("api-admin-list-wrong-token-401", code == 401, f"{code} {body}")
            code, body = req("POST", "/api/admin/pages",
                             {"slug": "community", "title": "Community", "content": "# Community\n\nBe kind."})
            check("api-create-no-token-401", code == 401, f"{code} {body}")
            code, body = req("POST", "/api/admin/pages",
                             {"slug": "community", "title": "Community", "content": "# Community\n\nBe kind."},
                             ADMIN)
            check("api-create-201", code == 201 and body.get("slug") == "community", f"{code} {body}")
            code, body = req("POST", "/api/admin/pages",
                             {"slug": "community", "title": "Dup", "content": "x"}, ADMIN)
            check("api-create-duplicate-409", code == 409, f"{code} {body}")
            code, body = req("POST", "/api/admin/pages",
                             {"slug": "privacy", "title": "Fake", "content": "x"}, ADMIN)
            check("api-create-reserved-422", code == 422, f"{code} {body}")
            code, body = req("POST", "/api/admin/pages",
                             {"slug": "Bad Slug", "title": "T", "content": "x"}, ADMIN)
            check("api-create-bad-slug-422", code == 422, f"{code} {body}")
            code, body = req("POST", "/api/admin/pages",
                             {"slug": "empty-title", "title": "", "content": "x"}, ADMIN)
            check("api-create-empty-title-422", code == 422, f"{code} {body}")
            code, body = req("GET", "/api/pages/community")
            check("api-public-get-200", code == 200 and body.get("title") == "Community"
                  and "Be kind" in body.get("content", ""), f"{code} {body}")
            code, body = req("GET", "/api/pages")
            check("api-public-list-one", code == 200 and body.get("pages") == [{"slug": "community", "title": "Community"}], f"{code} {body}")
            code, body = req("GET", "/api/admin/pages", headers=ADMIN)
            check("api-admin-list-one", code == 200 and len(body.get("pages", [])) == 1, f"{code} {body}")
            code, body = req("PATCH", "/api/admin/pages/community",
                             {"title": "Our Community"}, ADMIN)
            check("api-update-200", code == 200 and body.get("title") == "Our Community", f"{code} {body}")
            code, body = req("PATCH", "/api/admin/pages/ghost", {"title": "x"}, ADMIN)
            check("api-update-unknown-404", code == 404, f"{code} {body}")
            code, body = req("PATCH", "/api/admin/pages/community", {"visible": False}, ADMIN)
            check("api-hide-200", code == 200 and body.get("visible") is False, f"{code} {body}")
            code, body = req("GET", "/api/pages/community")
            check("api-hidden-public-404", code == 404, f"{code} {body}")
            code, body = req("GET", "/api/pages")
            check("api-hidden-excluded-from-list", code == 200 and body.get("pages") == [], f"{code} {body}")
            code, body = req("GET", "/api/admin/pages", headers=ADMIN)
            check("api-admin-still-lists-hidden", code == 200 and len(body.get("pages", [])) == 1, f"{code} {body}")
            code, body = req("PATCH", "/api/admin/pages/community", {"visible": True}, ADMIN)
            check("api-show-again-200", code == 200 and body.get("visible") is True, f"{code} {body}")
            code, body = req("GET", "/api/pages/community")
            check("api-public-get-again-200", code == 200, f"{code} {body}")
            code, body = req("DELETE", "/api/admin/pages/community", headers=ADMIN)
            check("api-delete-200", code == 200, f"{code} {body}")
            code, body = req("GET", "/api/pages/community")
            check("api-deleted-404", code == 404, f"{code} {body}")
            code, body = req("DELETE", "/api/admin/pages/community", headers=ADMIN)
            check("api-delete-unknown-404", code == 404, f"{code} {body}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    print(f"\nCustom pages tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

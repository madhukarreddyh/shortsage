"""One-time setup: create the throwaway ShortSage test user in Supabase
(pre-confirmed, so the browser checks can sign in through the normal
login endpoint). The password is random, stored ONLY in
~/workspace/pwcheck/.test_user_pw (0600) — never in chat or memory.
Re-running is safe: an existing user gets its password reset + confirm.
"""
import os
import secrets
import string
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
from app import supabase_auth as sa

url = os.environ["SUPABASE_URL"].rstrip("/")
svc = os.environ["SUPABASE_SERVICE_KEY"]
email = "test-user@shortsage.dev"
pw = "".join(secrets.choice(string.ascii_letters + string.digits + "!@#") for _ in range(20))
client = sa._client()

r = client.post(
    f"{url}/auth/v1/admin/users",
    headers={"apikey": svc, "Authorization": f"Bearer {svc}", "Content-Type": "application/json"},
    json={"email": email, "password": pw, "email_confirm": True, "user_metadata": {"name": "ShortSage Test"}},
)
print("create:", r.status_code, r.text[:200])
uid = ""
if r.status_code in (200, 201):
    uid = r.json().get("id", "")
elif r.status_code == 422 and "already been registered" in r.text:
    users = client.get(f"{url}/auth/v1/admin/users", headers={"apikey": svc, "Authorization": f"Bearer {svc}"}).json().get("users", [])
    u = next((x for x in users if x["email"] == email), None)
    uid = (u or {}).get("id", "")
    print("existing user:", uid)
    if uid:
        r3 = client.put(
            f"{url}/auth/v1/admin/users/{uid}",
            headers={"apikey": svc, "Authorization": f"Bearer {svc}", "Content-Type": "application/json"},
            json={"email_confirm": True, "password": pw},
        )
        print("confirm+reset:", r3.status_code, r3.text[:120])
else:
    print("FAILED to create the test user")
    sys.exit(1)

# Verify the normal app login works with this user, and that the gate
# lets the real Bearer token through. Localhost calls must NOT use the
# egress proxy (it times out on 127.0.0.1).
import httpx

local = httpx.Client(timeout=30, trust_env=False)
r4 = local.post(
    "http://127.0.0.1:8000/api/auth/login",
    json={"email": email, "password": pw},
)
print("app login:", r4.status_code, r4.text[:160])
tok = r4.json().get("access_token", "") if r4.status_code == 200 else ""
if tok:
    r5 = local.get(
        "http://127.0.0.1:8000/api/projects",
        headers={"Authorization": f"Bearer {tok}"},
    )
    print("gated projects with real token:", r5.status_code, r5.text[:120])
    pwfile = "/home/hatch/workspace/pwcheck/.test_user_pw"
    with open(pwfile, "w") as f:
        f.write(pw)
    os.chmod(pwfile, 0o600)
    print("test password saved to pwcheck/.test_user_pw (0600)")
else:
    print("FAILED to sign in as the test user")
    sys.exit(1)

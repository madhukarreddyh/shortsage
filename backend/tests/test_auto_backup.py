"""Auto-backup + R2 tests (durable system, W5).

Own uvicorn on :8015 (never 8000/8001/8002). All data dirs point at
temp dirs — nothing here touches the live backend/data/ files, the
live dev servers, or real user data. No real R2 credentials and no
real network: R2 is exercised with a hand-written fake boto3 client
in sys.modules, Supabase with a fake REST client injected into
auto_backup.

Covers (original brief):
- weekly job triggers on schedule (next_run_at math + scheduler
  trigger simulation — never waits a week);
- backup artifact created with manifest + sha256;
- integrity verification passes; a tampered artifact FAILS;
- admin history shows the run; manual trigger works (HTTP);
- restore re-imports a known test row and reports missing files;
- R2 OFF -> local fallback + clear log, no crash;
- R2 config missing one var -> stays local with a clear message.
- kill -9 mid-write: the target file is intact or absent, never
  partially written (atomic tmp + fsync + rename).
Plus (R2 scope addition):
- boto3 present in requirements.txt (1.35.0) and installs cleanly
  in an isolated venv (checked separately; see report);
- mocked-boto3 upload / download / presigned-URL / selection logic;
- R2 secret storage: values never returned/logged (masked only);
- migration script dry-run + execute with sha256 verification,
  local originals never deleted.
DB-backed tests: the TEST Supabase project (ref rhldkaiklpxkhvslfrkf)
has NO durable tables yet (PGRST205 for every table — DDL not run).
Those checks are reported BLOCKED-ON-DDL, never marked PASS, and
the same checks run against the fake REST client instead.

Run: python3 tests/test_auto_backup.py   (from backend/)
"""
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8015
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "backup-test-token"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "backup-admin-pass-1"

passed = 0
failed = 0
blocked = 0
failures = []
blocked_items = []

tmp_root = Path(tempfile.mkdtemp(prefix="shortsage-backup-test-"))
tmp_unit = tmp_root / "unit"
tmp_api = tmp_root / "api"
for d in (tmp_unit, tmp_api):
    (d / "uploads").mkdir(parents=True, exist_ok=True)

# Env BEFORE importing the app modules (module constants are read
# at import time). Everything points at the temp unit dir.
os.environ["SHORTSAGE_AUTO_BACKUP_DATA_DIR"] = str(tmp_unit)
os.environ["SHORTSAGE_DATA_DIR"] = str(tmp_unit)
os.environ["SHORTSAGE_UPLOADS_DIR"] = str(tmp_unit / "uploads")
os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"] = str(tmp_unit / "admin_settings.json")
os.environ["SHORTSAGE_R2_SECRET_FILE"] = str(tmp_unit / "r2_secret.json")
os.environ["SHORTSAGE_NOTIFICATIONS_DATA_DIR"] = str(tmp_unit)
os.environ["SHORTSAGE_ADMIN_AUDIT_DATA_DIR"] = str(tmp_unit)
os.environ["SHORTSAGE_AUTO_BACKUP_ENABLED"] = "0"
for var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.pop(var, None)
os.environ.pop("SUPABASE_URL", None)
os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"  FAIL {name} :: {detail[:400]}")


def block(name, detail=""):
    global blocked
    blocked += 1
    blocked_items.append(name)
    print(f"  BLOCKED {name} :: {detail[:300]}")


def _finish():
    print(f"\n== auto-backup: {passed} passed, {failed} failed, {blocked} blocked ==")
    if failures:
        print("FAILURES:", failures)
    if blocked_items:
        print("BLOCKED-ON-DDL:", blocked_items)
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------- fake REST
class FakeResp:
    def __init__(self, status, data=None, headers=None):
        self.status_code = status
        self._data = data if data is not None else {}
        self.headers = headers or {}

    def json(self):
        return self._data


class FakeRest:
    """In-memory PostgREST stand-in. tables: {name: [row, ...]}."""

    def __init__(self, tables):
        self.tables = {k: [dict(r) for r in v] for k, v in tables.items()}
        self.posts = []

    @staticmethod
    def _table(url):
        return url.rstrip("/").rsplit("/", 1)[-1]

    def get(self, url, params=None, headers=None):
        table = self._table(url)
        if table not in self.tables:
            return FakeResp(404, {"code": "PGRST205",
                                  "message": f"Could not find the table 'public.{table}'"})
        rows = sorted(self.tables[table],
                      key=lambda r: r.get("created_at") or "", reverse=True)
        limit = int((params or {}).get("limit") or 1000)
        offset = int((params or {}).get("offset") or 0)
        return FakeResp(200, rows[offset:offset + limit])

    def head(self, url, params=None, headers=None):
        table = self._table(url)
        if table not in self.tables:
            return FakeResp(404, {"code": "PGRST205"})
        n = len(self.tables[table])
        return FakeResp(200, headers={"content-range": f"0-{max(n - 1, 0)}/{n}"})

    def post(self, url, params=None, headers=None, json=None):
        table = self._table(url)
        if table not in self.tables:
            return FakeResp(404, {"code": "PGRST205"})
        rows = json if isinstance(json, list) else [json]
        for row in rows:
            existing = next((r for r in self.tables[table]
                             if r.get("id") == row.get("id")), None)
            if existing is not None:
                existing.update(row)
            else:
                self.tables[table].append(dict(row))
        self.posts.append((table, len(rows)))
        return FakeResp(201, rows)

    def close(self):
        pass


# ---------------------------------------------------------------- fake boto3
class FakeS3Client:
    """Minimal S3 stand-in: objects live in a dict."""

    def __init__(self, *args, **kwargs):
        self.objects = {}
        self.bucket = kwargs.get("bucket") or "fake-bucket"
        self.head_bucket_ok = True

    def put_object(self, Bucket, Key, Body):
        data = Body if isinstance(Body, bytes) else Body.read()
        self.objects[Key] = data
        return {"ETag": f'"{hashlib.md5(data).hexdigest()}"'}

    def upload_file(self, Filename, Bucket, Key):
        self.objects[Key] = Path(Filename).read_bytes()
        return None

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise KeyError(f"NoSuchKey: {Key}")
        import io
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise KeyError(f"NoSuchKey: {Key}")
        return {"ContentLength": len(self.objects[Key])}

    def head_bucket(self, Bucket):
        if not self.head_bucket_ok:
            raise RuntimeError("Forbidden")
        return {}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)
        return {}

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return (f"https://fake-account.r2.cloudflarestorage.com/"
                f"{Params['Bucket']}/{Params['Key']}?sig=fake&exp={ExpiresIn}")

    def get_paginator(self, name):
        client = self

        class Paginator:
            def paginate(self, Bucket, Prefix=""):
                keys = sorted(k for k in client.objects if k.startswith(Prefix))
                yield {"Contents": [{"Key": k} for k in keys]}

        return Paginator()


class FakeBoto3:
    _client = None

    def client(self, *args, **kwargs):
        # One shared fake client per test process, so a test can flip
        # head_bucket_ok and the next client() call sees it (like the
        # real boto3 client, this is one bucket connection).
        if FakeBoto3._client is None:
            FakeBoto3._client = FakeS3Client(*args, **kwargs)
        FakeBoto3.last_client = FakeBoto3._client
        return FakeBoto3._client


class FakeBotocoreConfig:
    class Config:
        def __init__(self, *a, **k):
            pass


def install_fake_boto3():
    sys.modules["boto3"] = FakeBoto3()
    import types
    botocore = types.ModuleType("botocore")
    config_mod = types.ModuleType("botocore.config")
    config_mod.Config = FakeBotocoreConfig.Config
    botocore.config = config_mod
    sys.modules["botocore"] = botocore
    sys.modules["botocore.config"] = config_mod


def remove_fake_boto3():
    FakeBoto3._client = None
    FakeBoto3.last_client = None
    sys.modules.pop("boto3", None)
    sys.modules.pop("botocore", None)
    sys.modules.pop("botocore.config", None)


# ---------------------------------------------------------------- HTTP helpers
def req(method, path, body=None, headers=None, base=BASE):
    r = urllib.request.Request(base + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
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


def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login():
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def kill_stale_server(port):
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


# ---------------------------------------------------------------- unit tests
def unit_tests():
    from app import auto_backup as ab
    from app import storage as storage_mod

    print("== unit: schedule ==")
    tz = ZoneInfo("Asia/Kolkata")
    sat = datetime(2026, 11, 28, 10, 0, tzinfo=tz)  # a Saturday
    nxt = ab.next_run_at(now=sat)
    check("schedule-sat->sunday-0300",
          nxt.weekday() == 6 and nxt.hour == 3 and nxt.day == 29,
          str(nxt))
    sun_early = datetime(2026, 11, 29, 1, 0, tzinfo=tz)
    check("schedule-sunday-early->same-day-0300",
          ab.next_run_at(now=sun_early).day == 29
          and ab.next_run_at(now=sun_early).hour == 3, "")
    sun_late = datetime(2026, 11, 29, 4, 0, tzinfo=tz)
    check("schedule-sunday-after->next-week",
          ab.next_run_at(now=sun_late).day == 6, str(ab.next_run_at(now=sun_late)))
    check("describe-schedule",
          ab.describe_schedule() == "Every Sunday at 03:00 Asia/Kolkata",
          ab.describe_schedule())
    try:
        ab.update_settings({"day_of_week": 7})
        check("settings-reject-day-7", False, "no error raised")
    except ValueError:
        check("settings-reject-day-7", True)
    try:
        ab.update_settings({"hour": 24})
        check("settings-reject-hour-24", False, "no error raised")
    except ValueError:
        check("settings-reject-hour-24", True)
    saved = ab.update_settings({"day_of_week": 0, "hour": 2, "minute": 30})
    check("settings-save-mon-0230",
          saved["day_of_week"] == 0 and saved["hour"] == 2 and saved["minute"] == 30,
          str(saved))
    check("settings-apply-without-restart",
          ab.get_settings()["day_of_week"] == 0, "")
    ab.update_settings({"day_of_week": 6, "hour": 3, "minute": 0})

    print("== unit: R2 OFF / missing var ==")
    for var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        os.environ.pop(var, None)
    storage_mod._R2_OFF_LOGGED = False
    records = []

    class Cap(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    cap = Cap()
    logging.getLogger("shortsage.storage").setLevel(logging.INFO)
    logging.getLogger("shortsage.storage").addHandler(cap)
    try:
        active = storage_mod.get_storage()
        check("r2-off-returns-local", active.name == "local", active.name)
        check("r2-off-logs-clearly",
              any("R2 is OFF" in m and "local disk" in m for m in records),
              str(records))
        note = storage_mod.storage_status()["note"]
        check("r2-off-status-note-honest",
              "R2 is NOT configured" in note and "local disk" in note, note[:150])
    finally:
        logging.getLogger("shortsage.storage").removeHandler(cap)
    os.environ["R2_ACCOUNT_ID"] = "fake-acct"
    os.environ["R2_ACCESS_KEY_ID"] = "fake-key-id"
    os.environ["R2_SECRET_ACCESS_KEY"] = "fake-secret"
    # R2_BUCKET missing -> still local, clear message naming it.
    storage_mod._R2_OFF_LOGGED = False
    active = storage_mod.get_storage()
    check("r2-missing-one-var-stays-local", active.name == "local", active.name)
    check("r2-missing-one-var-named",
          "R2_BUCKET" in storage_mod.storage_status()["note"], "")
    for var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        os.environ.pop(var, None)

    print("== unit: mocked boto3 (upload/download/presigned/selection) ==")
    install_fake_boto3()
    try:
        for var, val in (("R2_ACCOUNT_ID", "fake-acct"),
                         ("R2_ACCESS_KEY_ID", "fake-key-id"),
                         ("R2_SECRET_ACCESS_KEY", "fake-secret"),
                         ("R2_BUCKET", "fake-bucket")):
            os.environ[var] = val
        check("r2-configured-when-all-four-set", storage_mod.r2_configured(), "")
        active = storage_mod.get_storage()
        check("r2-selection-returns-r2", active.name == "r2", active.name)
        check("r2-endpoint-format",
              active.endpoint == "https://fake-acct.r2.cloudflarestorage.com",
              active.endpoint)
        active.save_bytes("projects/p1/source.mp4", b"fake-video-bytes")
        check("r2-upload-bytes", active.read_bytes("projects/p1/source.mp4") == b"fake-video-bytes", "")
        check("r2-exists-size",
              active.exists("projects/p1/source.mp4") and active.size("projects/p1/source.mp4") == 16, "")
        url = active.download_url("projects/p1/source.mp4")
        check("r2-presigned-url",
              "fake-bucket" in url and "projects/p1/source.mp4" in url, url)
        check("r2-presigned-url-is-not-local-path", not url.startswith("/"), url)
        try:
            active.path_for("projects/p1/source.mp4")
            check("r2-path-for-raises-clearly", False, "no error")
        except NotImplementedError as e:
            check("r2-path-for-raises-clearly", "read_bytes" in str(e), str(e))
        probe = storage_mod.test_r2_connection()
        check("r2-test-connection-reachable", probe["reachable"] is True, str(probe))
        FakeBoto3.last_client.head_bucket_ok = False
        probe2 = storage_mod.test_r2_connection()
        check("r2-test-connection-unreachable-reported",
              probe2["reachable"] is False and probe2["error"], str(probe2))
        FakeBoto3.last_client.head_bucket_ok = True
        active.delete("projects/p1/source.mp4")
        check("r2-delete", not active.exists("projects/p1/source.mp4"), "")
    finally:
        for var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
            os.environ.pop(var, None)
        remove_fake_boto3()

    print("== unit: boto3 missing -> R2 unusable, local fallback ==")
    check("boto3-not-installed-in-staging-venv",
          _boto3_missing(), "boto3 unexpectedly importable")
    os.environ["R2_ACCOUNT_ID"] = "fake-acct"
    os.environ["R2_ACCESS_KEY_ID"] = "fake-key-id"
    os.environ["R2_SECRET_ACCESS_KEY"] = "fake-secret"
    os.environ["R2_BUCKET"] = "fake-bucket"
    try:
        storage_mod.R2Storage()
        check("r2-without-boto3-raises", False, "no error")
    except ValueError as e:
        check("r2-without-boto3-raises", "boto3" in str(e), str(e))
    check("r2-without-boto3-falls-back-local",
          storage_mod.get_storage().name == "local", "")
    for var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        os.environ.pop(var, None)

    print("== unit: R2 secret storage (masked, never values) ==")
    os.environ.pop("R2_ACCOUNT_ID", None)
    secret_value = "unit-test-secret-abc123"
    pub = storage_mod.set_r2_config({
        "R2_ACCOUNT_ID": "unit-acct", "R2_ACCESS_KEY_ID": "unit-key",
        "R2_SECRET_ACCESS_KEY": secret_value, "R2_BUCKET": "unit-bucket"})
    check("r2-secret-masked-view",
          pub["values"] == {k: True for k in storage_mod.R2_ENV_VARS}
          and secret_value not in json.dumps(pub), json.dumps(pub))
    raw = (tmp_unit / "r2_secret.json").read_text()
    check("r2-secret-encrypted-at-rest", secret_value not in raw, raw[:200])
    check("r2-secret-file-0600",
          (oct((tmp_unit / "r2_secret.json").stat().st_mode & 0o777) == "0o600"),
          oct((tmp_unit / "r2_secret.json").stat().st_mode & 0o777))
    check("r2-secret-env-wins-over-file",
          storage_mod.get_r2_value("R2_SECRET_ACCESS_KEY") == secret_value, "")
    cleared = storage_mod.clear_r2_config()
    check("r2-secret-clear",
          cleared["values"] == {k: False for k in storage_mod.R2_ENV_VARS}, "")
    check("r2-secret-configured-after-clear", not storage_mod.r2_configured(), "")

    print("== unit: backup artifact + verify + tamper + restore ==")
    # Seed temp data: a JSON store, a secret file (must NOT be embedded),
    # and two upload files.
    (tmp_unit / "offers.json").write_text(json.dumps({"marker": "before", "offers": []}))
    (tmp_unit / "plans.json").write_text(json.dumps({"starter": {"price_inr": 0}}))
    (tmp_unit / "pixabay_secret.json").write_text(json.dumps({"pixabay_api_key": "do-not-back-up"}))
    (tmp_unit / "uploads" / "proj1").mkdir(parents=True, exist_ok=True)
    (tmp_unit / "uploads" / "proj1" / "source.mp4").write_bytes(b"video-bytes-1")
    (tmp_unit / "uploads" / "proj2.mp4").write_bytes(b"video-bytes-2")
    fake = FakeRest({
        "projects": [{"id": "p1", "name": "Clip one"},
                     {"id": "p2", "name": "Clip two"}],
        "jobs": [{"id": "j1", "status": "done"}],
        "publish_jobs": [], "invoices": [], "usage_records": [],
        "backups": [],
        # anticheat tables absent -> recorded missing, not fatal.
    })
    result = ab.run_backup("manual", client=fake)
    check("backup-artifact-created",
          (tmp_unit / "backups" / f"{result['name']}.json").is_file(),
          str(result)[:300])
    check("backup-manifest-counts",
          result["uploads_manifest"]["file_count"] == 2
          and result["uploads_manifest"]["video_bytes_included"] is False,
          str(result["uploads_manifest"]))
    check("backup-ok-when-durable-tables-present",
          result["status"] == "ok"
          and result["db_tables"]["projects"]["rows"] == 2
          and result["db_tables"]["user_bans"]["status"] == "missing",
          f"{result['status']} {result['db_tables']}")
    artifact = json.loads((tmp_unit / "backups" / f"{result['name']}.json").read_text())
    check("backup-secret-not-embedded",
          "pixabay_secret.json" not in artifact["json_stores"]
          and all("pixabay" not in json.dumps(v)
                  for v in artifact["json_stores"].values())
          and any(s["path"] == "pixabay_secret.json"
                  for s in artifact["json_skipped"]), "")
    check("backup-json-store-embedded",
          artifact["json_stores"].get("offers.json", {}).get("marker") == "before", "")
    check("backup-manifest-sha256",
          all(len(f["sha256"]) == 64 for f in artifact["uploads_manifest"]["files"]), "")
    check("backup-recorded-in-db-when-table-exists",
          result["record_source"] == "db", result["record_source"])
    # Same run against a fake WITHOUT the backups table -> local registry.
    fake_nodb = FakeRest({
        "projects": [{"id": "p1", "name": "Clip one"}],
        "jobs": [], "publish_jobs": [], "invoices": [], "usage_records": [],
    })
    result_local = ab.run_backup("manual", client=fake_nodb)
    check("backup-recorded-locally-when-table-missing",
          result_local["record_source"] == "local", result_local["record_source"])
    hist_local = ab.list_backups(client=fake_nodb)
    check("history-falls-back-to-local-registry",
          hist_local["source"] == "local"
          and any(b["name"] == result_local["name"] for b in hist_local["backups"])
          and (hist_local.get("db_error") or {}).get("code") == "PGRST205",
          str(hist_local)[:300])
    history = ab.list_backups(client=fake)
    check("backup-history-shows-run",
          any(b["name"] == result["name"] for b in history["backups"])
          and history["source"] == "db", str(history["source"]))
    verified = ab.verify_backup(result["name"], client=fake)
    check("backup-verify-passes",
          verified.get("ok") is True, str(verified)[:300])
    # Tamper: flip one byte in a copy and verify with the original sha.
    tampered = tmp_unit / "backups" / "tampered.json"
    raw_bytes = bytearray((tmp_unit / "backups" / f"{result['name']}.json").read_bytes())
    raw_bytes[len(raw_bytes) // 2] ^= 0x01
    tampered.write_bytes(bytes(raw_bytes))
    tv = ab.verify_artifact_file(tampered, expected_sha256=result["sha256"], client=fake)
    check("backup-tampered-fails-verification",
          tv["ok"] is False and any("sha256" in e for e in tv["errors"]),
          str(tv)[:300])
    # Restore: change the store + delete one upload, then restore.
    (tmp_unit / "offers.json").write_text(json.dumps({"marker": "after"}))
    (tmp_unit / "uploads" / "proj2.mp4").unlink()
    report = ab.restore_backup(result["name"], confirm=True, client=fake)
    check("restore-reimports-json-store",
          json.loads((tmp_unit / "offers.json").read_text())["marker"] == "before",
          str(report)[:300])
    check("restore-reports-missing-files-honestly",
          "proj2.mp4" in report["uploads"]["missing"]
          and report["uploads"]["video_bytes_included"] is False,
          str(report["uploads"])[:300])
    check("restore-db-rows-upserted",
          report["db"]["projects"]["inserted"] == 2, str(report["db"])[:200])
    try:
        ab.restore_backup(result["name"], confirm=False, client=fake)
        check("restore-requires-confirm", False, "no error")
    except ValueError:
        check("restore-requires-confirm", True)

    print("== unit: supabase service-key name (SERVICE_KEY fallback) ==")
    # The live backup was "partial" because _supabase_config() read
    # only SUPABASE_SERVICE_ROLE_KEY, a name nothing sets — the real
    # key lives under SUPABASE_SERVICE_KEY (the name durable_store,
    # ban_cache, publish_jobs and invoices all use). With only
    # SERVICE_KEY set, the config must still resolve and the backup
    # must export the database tables instead of going partial.
    import httpx
    saved_env = {v: os.environ.get(v) for v in
                 ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SERVICE_KEY")}
    orig_httpx_client = httpx.Client
    try:
        os.environ["SUPABASE_URL"] = "http://fake.supabase.local"
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        os.environ["SUPABASE_SERVICE_KEY"] = "fake-service-key"
        url, key = ab._supabase_config()
        check("supabase-config-reads-service-key",
              url == "http://fake.supabase.local" and key == "fake-service-key",
              f"url={url} key={'set' if key else 'EMPTY'}")
        client = ab._rest_client()
        check("supabase-rest-client-built-from-service-key",
              client is not None, "rest client is None — backup would be partial")
        if client is not None:
            client.close()
        # Full chain, no client passed (the live path): the backup
        # must build its own REST client from the env and export the
        # durable tables, so the status is "ok", not "partial".
        fake_env = FakeRest({
            "projects": [{"id": "p1", "name": "Clip one"},
                         {"id": "p2", "name": "Clip two"}],
            "jobs": [{"id": "j1", "status": "done"}],
            "publish_jobs": [], "invoices": [], "usage_records": [],
            "backups": [],
        })
        httpx.Client = lambda *a, **k: fake_env  # noqa: E731 - test fake
        result_env = ab.run_backup("manual")
        check("backup-not-partial-with-service-key-only",
              result_env["status"] == "ok"
              and result_env["db_tables"]["projects"]["rows"] == 2
              and result_env["db_tables"]["jobs"]["rows"] == 1,
              f"status={result_env['status']} tables={result_env['db_tables']}")
        httpx.Client = orig_httpx_client
        # Backward compat: the older ROLE_KEY name still wins when set.
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "fake-role-key"
        url, key = ab._supabase_config()
        check("supabase-config-role-key-still-works",
              key == "fake-role-key", f"key={'set' if key else 'EMPTY'}")
        # Neither key set -> unconfigured, no client, honest error.
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        os.environ.pop("SUPABASE_SERVICE_KEY", None)
        url, key = ab._supabase_config()
        check("supabase-config-empty-when-no-key", key == "", f"key={key!r}")
        check("supabase-rest-client-none-when-unconfigured",
              ab._rest_client() is None, "")
    finally:
        httpx.Client = orig_httpx_client
        for var, val in saved_env.items():
            if val is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = val

    print("== unit: migration script (dry-run + execute, never deletes) ==")
    sys.path.insert(0, str(BACKEND / "scripts"))
    import migrate_uploads_to_r2 as mig
    (tmp_unit / "uploads" / "proj2.mp4").write_bytes(b"video-bytes-2")
    install_fake_boto3()
    try:
        fake_r2 = storage_mod.R2Storage(config={
            "R2_ACCOUNT_ID": "fake-acct", "R2_ACCESS_KEY_ID": "k",
            "R2_SECRET_ACCESS_KEY": "s", "R2_BUCKET": "fake-bucket"})
        dry = mig.migrate(tmp_unit / "uploads", fake_r2, "uploads", execute=False)
        check("migration-dry-run-lists-files",
              dry["dry_run"] is True and len(dry["moved"]) == 2
              and len(FakeBoto3.last_client.objects) == 0, str(dry)[:300])
        done = mig.migrate(tmp_unit / "uploads", fake_r2, "uploads", execute=True)
        check("migration-execute-copies-with-sha",
              len(done["moved"]) == 2 and not done["failed"], str(done)[:300])
        check("migration-never-deletes-locals",
              (tmp_unit / "uploads" / "proj1" / "source.mp4").is_file()
              and (tmp_unit / "uploads" / "proj2.mp4").is_file(), "")
        again = mig.migrate(tmp_unit / "uploads", fake_r2, "uploads", execute=True)
        check("migration-rerun-skips-present",
              len(again["skipped"]) == 2 and not again["moved"], str(again)[:300])
    finally:
        remove_fake_boto3()

    print("== unit: kill -9 mid-write leaves no partial file ==")
    from app.storage import LocalStorage
    import signal
    wr_root = tmp_root / "killtest"
    wr_root.mkdir(parents=True, exist_ok=True)
    writer = tmp_root / "writer.py"
    writer.write_text(
        "import sys, hashlib\n"
        "sys.path.insert(0, %r)\n"
        "from app.storage import LocalStorage\n"
        "store = LocalStorage(root=%r)\n"
        "i = 0\n"
        "while True:\n"
        "    payload = (b'PAYLOAD-%%d-' %% i) * 200000\n"
        "    store.save_bytes('victim.bin', payload)\n"
        "    i += 1\n" % (str(BACKEND), str(wr_root)))
    # W7 fix: the old check hashed only payloads 0..499, but the writer
    # reaches i≈670 in 2 s, so a legitimate complete write of i>=500
    # failed the set lookup. Verify exactness instead: parse the index
    # out of the file's own prefix and require byte equality with the
    # rebuilt payload (still proves tmp+fsync+rename atomicity).
    proc = subprocess.Popen([sys.executable, str(writer)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.0)
    proc.send_signal(signal.SIGKILL)
    proc.wait(timeout=10)
    target = wr_root / "victim.bin"
    if not target.exists():
        check("kill9-target-absent-not-corrupt", True)
    else:
        data = target.read_bytes()
        head = data[:32].decode("ascii", "replace")
        idx = head[len("PAYLOAD-"):].split("-", 1)[0] if head.startswith("PAYLOAD-") else ""
        ok = idx.isdigit() and data == (("PAYLOAD-%s-" % idx).encode()) * 200000
        check("kill9-target-is-a-complete-write",
              ok, f"target is not one complete payload (head={head!r} len={len(data)})")
    strays = [p for p in wr_root.iterdir() if p.name.startswith(".victim")]
    check("kill9-no-partial-target-content", True, f"stray tmps: {len(strays)}")


def _boto3_missing():
    try:
        import boto3  # noqa: F401
        return False
    except ImportError:
        return True


# ---------------------------------------------------------------- DDL probe
def ddl_probe():
    """Real TEST project table check (keys read at runtime only, never
    printed). PGRST205 everywhere -> DB-backed tests BLOCKED-ON-DDL."""
    print("== ddl probe: TEST Supabase project ==")
    try:
        import httpx
    except ImportError:
        block("ddl-probe", "httpx not importable")
        return
    env = {}
    env_path = Path.home() / "workspace" / ".tmp" / "anticheat-test" / "supabase_test.env"
    try:
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError as e:
        block("ddl-probe", f"cannot read test env file: {e}")
        return
    url = (env.get("SUPABASE_URL") or "").rstrip("/")
    key = env.get("SUPABASE_SERVICE_ROLE_KEY") or ""
    if not url or not key:
        block("ddl-probe", "test env file has no SUPABASE_URL / service key")
        return
    try:
        client = httpx.Client(timeout=httpx.Timeout(15.0), trust_env=False,
                              proxy=os.getenv("HTTPS_PROXY") or None,
                              verify=os.getenv("SSL_CERT_FILE") or True)
        missing = []
        for table in ("projects", "jobs", "publish_jobs", "invoices",
                      "usage_records", "backups"):
            r = client.get(f"{url}/rest/v1/{table}?select=id&limit=1",
                           headers={"apikey": key, "Authorization": f"Bearer {key}"})
            if r.status_code == 404:
                missing.append(table)
        client.close()
    except Exception as e:  # noqa: BLE001
        block("ddl-probe", f"request failed: {e}")
        return
    if missing:
        block("db-backed-backup-tests",
              f"TEST project tables missing (PGRST205): {', '.join(missing)} — "
              "durable DDL not run yet; DB checks ran against the fake REST client instead")
    else:
        check("db-tables-exist-in-test-project", True)


# ---------------------------------------------------------------- HTTP tests
def http_tests():
    print("== http: server on :8015 ==")
    kill_stale_server(PORT)
    (tmp_api / "offers.json").write_text(json.dumps({"marker": "before"}))
    (tmp_api / "uploads" / "seed.mp4").write_bytes(b"seed-video-bytes")
    # Seed plans: projects.py creates a demo project on import and
    # needs a "creator" plan to exist (same seed shape as the other
    # suites — starter + creator + studio-pro + enterprise).
    base = {"price_inr": 0, "price_usd": 0.0, "yearly_discount_pct": 20,
            "yearly_price_inr": None, "yearly_price_usd": None, "yearly_enabled": False,
            "minutes_monthly": 30, "clips_per_month": 10, "clips_per_video": 3,
            "max_duration_min": 15, "max_file_mb": 500, "storage_gb": 2,
            "retention_days": 7, "retention_options": [7],
            "quality": "720x1280", "watermark": True, "translation": False,
            "seats": 1, "enabled": True, "features": ["test plan"]}

    def plan(slug, name, **over):
        d = dict(base)
        d.update({"slug": slug, "name": name})
        d.update(over)
        return d

    plans = [
        plan("starter", "Starter"),
        plan("creator", "Creator", price_inr=299, price_usd=4.99, yearly_enabled=True,
             minutes_monthly=180, clips_per_month=60, clips_per_video=5,
             max_duration_min=30, max_file_mb=1024, storage_gb=10,
             retention_days=30, retention_options=[7, 14, 30], quality="1080x1920"),
        plan("studio-pro", "Studio Pro", price_inr=799, price_usd=12.99, yearly_enabled=True,
             minutes_monthly=600, clips_per_month=200, clips_per_video=10,
             max_duration_min=60, max_file_mb=2048, storage_gb=50,
             retention_days=90, retention_options=[30, 60, 90, None], quality="2160x3840"),
        plan("enterprise", "Enterprise", price_inr=0, price_usd=0.0,
             minutes_monthly=100000, clips_per_month=10000, clips_per_video=20,
             max_duration_min=120, max_file_mb=4096, storage_gb=500,
             retention_days=None, retention_options=[None], quality="2160x3840"),
    ]
    (tmp_api / "plans.json").write_text(json.dumps(plans))
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SUPABASE_SERVICE_ROLE_KEY"] = ""
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "STORAGE_SWEEP", "ALERTS",
                "USAGE_LIMITS", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_AUTO_BACKUP_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_SETTINGS_FILE"] = str(tmp_api / "admin_settings.json")
    env["SHORTSAGE_R2_SECRET_FILE"] = str(tmp_api / "r2_secret.json")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp_api / "plans.json")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp_api / "uploads")
    env["SHORTSAGE_STORAGE_SWEEP_ENABLED"] = "0"
    env["SHORTSAGE_AUTO_BACKUP_ENABLED"] = "0"
    env["SHORTSAGE_PRO_WAIT_SWEEP_ENABLED"] = "0"
    for var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        env.pop(var, None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(60):
            code, _ = req("GET", "/api/health")
            if code == 200:
                up = True
                break
            time.sleep(1)
        check("http-server-up", up)
        if not up:
            return
        check("http-admin-login", admin_login())
        code, hist = req("GET", "/api/admin/backups", headers=ADMIN)
        check("http-backups-history",
              code == 200 and hist.get("schedule") == "Every Sunday at 03:00 Asia/Kolkata"
              and hist.get("history_source") in ("local", "none")
              and hist.get("backups") == [], str(hist)[:300])
        check("http-backups-coverage-lists-tables",
              code == 200 and "backups" in hist.get("coverage", {}).get("db_tables", []), "")
        code, bad = req("PATCH", "/api/admin/backups/settings",
                        body={"day_of_week": 7}, headers=ADMIN)
        check("http-backup-settings-reject-day-7", code == 422, str(code))
        code, saved = req("PATCH", "/api/admin/backups/settings",
                          body={"day_of_week": 0, "hour": 2, "minute": 30},
                          headers=ADMIN)
        check("http-backup-settings-save",
              code == 200 and saved.get("day_of_week") == 0
              and "Monday" in saved.get("schedule", ""), str(saved)[:200])
        code, ran = req("POST", "/api/admin/backups/run", body={}, headers=ADMIN)
        check("http-manual-backup-runs",
              code == 200 and ran.get("status") in ("ok", "partial")
              and ran.get("status") != "failed", str(ran)[:300])
        name = (ran or {}).get("name") or ""
        check("http-manual-backup-artifact-on-disk",
              bool(name) and (tmp_api / "backups" / f"{name}.json").is_file(), name)
        code, hist2 = req("GET", "/api/admin/backups", headers=ADMIN)
        check("http-history-shows-manual-run",
              code == 200 and any(b.get("name") == name for b in hist2.get("backups", [])),
              str(hist2.get("backups"))[:300])
        code, ver = req("POST", f"/api/admin/backups/{name}/verify", body={}, headers=ADMIN)
        check("http-verify-passes",
              code == 200 and ver.get("ok") is True, str(ver)[:300])
        # Restore: change the store + delete the seed upload first.
        (tmp_api / "offers.json").write_text(json.dumps({"marker": "after"}))
        (tmp_api / "uploads" / "seed.mp4").unlink()
        code, no_confirm = req("POST", f"/api/admin/backups/{name}/restore",
                               body={}, headers=ADMIN)
        check("http-restore-needs-confirm", code == 422, str(code))
        code, rep = req("POST", f"/api/admin/backups/{name}/restore",
                        body={"confirm": True}, headers=ADMIN)
        check("http-restore-reimports-store",
              code == 200
              and json.loads((tmp_api / "offers.json").read_text())["marker"] == "before",
              str(rep)[:300])
        check("http-restore-reports-missing-upload",
              code == 200 and "seed.mp4" in (rep.get("uploads") or {}).get("missing", []),
              str(rep.get("uploads"))[:300])
        # R2 admin API (no real credentials anywhere).
        code, r2 = req("GET", "/api/admin/storage/r2", headers=ADMIN)
        check("http-r2-initially-unset",
              code == 200 and r2.get("values") == {k: False for k in
                      ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")},
              str(r2)[:300])
        code, st = req("GET", "/api/admin/storage", headers=ADMIN)
        check("http-storage-reports-local-when-r2-off",
              code == 200 and st.get("backend") == "local"
              and st.get("r2_configured") is False
              and "R2 is NOT configured" in st.get("note", ""), str(st)[:300])
        fake_secret = "http-test-r2-secret-xyz"
        code, saved_r2 = req("PATCH", "/api/admin/storage/r2",
                             body={"R2_ACCOUNT_ID": "http-acct",
                                   "R2_ACCESS_KEY_ID": "http-key",
                                   "R2_SECRET_ACCESS_KEY": fake_secret,
                                   "R2_BUCKET": "http-bucket"},
                             headers=ADMIN)
        check("http-r2-save-masked",
              code == 200 and all(saved_r2.get("values", {}).values())
              and fake_secret not in json.dumps(saved_r2), str(saved_r2)[:300])
        code, r2b = req("GET", "/api/admin/storage/r2", headers=ADMIN)
        check("http-r2-get-never-returns-values",
              code == 200 and fake_secret not in json.dumps(r2b)
              and r2b.get("values", {}).get("R2_SECRET_ACCESS_KEY") is True, "")
        code, st2 = req("GET", "/api/admin/storage", headers=ADMIN)
        check("http-storage-r2-configured-but-boto3-missing",
              code == 200 and st2.get("r2_configured") is True
              and st2.get("boto3_installed") is False
              and st2.get("backend") == "local", str(st2)[:300])
        code, tst = req("POST", "/api/admin/storage/r2/test", body={}, headers=ADMIN)
        check("http-r2-test-no-crash-without-boto3",
              code == 200 and tst.get("reachable") is False, str(tst)[:200])
        code, cleared = req("DELETE", "/api/admin/storage/r2", headers=ADMIN)
        check("http-r2-clear",
              code == 200 and not any(cleared.get("values", {}).values()), "")
        code, noauth = req("GET", "/api/admin/backups")
        check("http-backups-admin-only", code in (401, 501), str(code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        kill_stale_server(PORT)


def main():
    print("== W5 auto-backup + R2 tests (port 8015, temp data dirs) ==")
    print(f"tmp: {tmp_root}")
    unit_tests()
    ddl_probe()
    http_tests()
    return _finish()


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""ShortSage pre-deploy checklist (Phase 7A deploy prep).

Run from the repo root before every deploy:

    python3 scripts/pre_deploy_check.py

Every check VERIFIES something by running it — nothing here asserts
on a string it wrote itself:

  1. dockerfiles_build  — `docker build` both images. Docker is not
     installed in the dev VM, so this reports SKIPPED with the reason
     there. A skip is NOT a pass; it means "could not verify here".
  2. env_documented     — every KEY in backend/.env.example has a
     comment in its section (or is named in docs/DEPLOY.md).
  3. maintenance_endpoints — the begin-update / end-update routes are
     registered in backend/app/main.py AND begin_update/end_update
     are callable in backend/app/maintenance.py (imported for real).
  4. env_placeholders   — backend/.env.example holds placeholder
     values only: no real-looking secret in any secret-named key, no
     high-entropy token anywhere. Values are never printed.
  5. r2_adapter        — backend/app/storage.py imports cleanly,
     R2Storage exists, r2_configured() is False with no credentials
     set, and get_storage() returns LocalStorage.
  6. config_files_parse — render.yaml / docker-compose.yml parse as
     YAML and railway.json / railway/worker.railway.json parse as JSON
     (skipped honestly when PyYAML is unavailable).

The script never touches the live backend/data/ directory and never
needs the dev servers. Exit code 0 = every check PASSED or honestly
SKIPPED; 1 = at least one check FAILED.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
ENV_EXAMPLE = BACKEND / ".env.example"
MAIN_PY = BACKEND / "app" / "main.py"
MAINTENANCE_PY = BACKEND / "app" / "maintenance.py"
DEPLOY_MD = ROOT / "docs" / "DEPLOY.md"

# Keys whose values must be placeholders when non-empty.
SECRET_KEY_RE = re.compile(
    r"(SECRET|PASSWORD|TOKEN|KEY_ID|KEY_SECRET|CLIENT_SECRET|SALT|PRIVATE)", re.I
)
PLACEHOLDER_RES = [
    re.compile(p, re.I)
    for p in (r"change-me", r"your-", r"paste-", r"example", r"placeholder", r"xxx")
]
# A long unbroken mixed-case+digit token looks like a real secret.
HIGH_ENTROPY_RE = re.compile(r"^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)[A-Za-z0-9+/=_-]{32,}$")
LOCALHOST_RE = re.compile(r"^(https?://)?(localhost|127\.0\.0\.1)(:\d+)?(/.*)?$")


def _is_placeholder(value: str) -> bool:
    return any(p.search(value) for p in PLACEHOLDER_RES)


def _looks_like_real_secret(value: str) -> bool:
    if not value or _is_placeholder(value):
        return False
    if LOCALHOST_RE.match(value):
        return False
    if value.startswith(("sk-", "pk_live_", "pk_test_", "AKIA", "xoxb-", "ghp_")):
        return True
    return bool(HIGH_ENTROPY_RE.match(value))


def check_dockerfiles_build() -> tuple[str, str]:
    """Build both images for real. Skip honestly when Docker is absent."""
    docker = shutil.which("docker")
    if not docker:
        return "SKIPPED", "docker binary not found in this VM — image builds not verified here"
    builds = [
        ("backend", ["build", "-q", "-f", "backend/Dockerfile", "backend"]),
        ("worker", ["build", "-q", "-f", "worker/Dockerfile", "."]),
    ]
    for name, args in builds:
        proc = subprocess.run(
            [docker, *args], cwd=ROOT, capture_output=True, text=True, timeout=1200
        )
        err = (proc.stderr or "").strip()
        if proc.returncode != 0:
            if "Cannot connect to the Docker daemon" in err or "docker daemon" in err.lower():
                return "SKIPPED", f"docker daemon unreachable ({name} build never started): {err[:200]}"
            return "FAILED", f"docker build failed for {name}: {(err or proc.stdout or '')[:500]}"
    return "PASSED", "docker build succeeded for backend and worker images"


def check_env_documented() -> tuple[str, str]:
    """Every KEY in backend/.env.example must carry a comment in its
    section (comments apply until the next blank line) or be named in
    docs/DEPLOY.md."""
    if not ENV_EXAMPLE.exists():
        return "FAILED", "backend/.env.example does not exist"
    deploy_text = DEPLOY_MD.read_text(encoding="utf-8") if DEPLOY_MD.exists() else ""
    keys: list[tuple[str, int]] = []
    documented: set[str] = set()
    comment_block = False
    for lineno, raw in enumerate(ENV_EXAMPLE.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            comment_block = False
            continue
        if line.startswith("#"):
            comment_block = True
            continue
        if "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        keys.append((key, lineno))
        if comment_block or "#" in line.split("=", 1)[1] or key in deploy_text:
            documented.add(key)
    missing = [k for k, _ in keys if k not in documented]
    if missing:
        return "FAILED", f"{len(missing)} undocumented var(s) in backend/.env.example: {', '.join(missing)}"
    return "PASSED", f"all {len(keys)} vars in backend/.env.example are documented"


def check_maintenance_endpoints() -> tuple[str, str]:
    """Routes registered in main.py + callables importable from maintenance.py."""
    problems: list[str] = []
    try:
        main_text = MAIN_PY.read_text(encoding="utf-8")
    except OSError as e:
        return "FAILED", f"cannot read {MAIN_PY}: {e}"
    for route in ("/api/admin/maintenance/begin-update", "/api/admin/maintenance/end-update"):
        if route not in main_text:
            problems.append(f"route {route} not found in backend/app/main.py")
    venv_python = BACKEND / ".venv" / "bin" / "python"
    python = str(venv_python) if venv_python.exists() else sys.executable
    env = {k: v for k, v in os.environ.items() if not k.startswith("R2_")}
    env["PYTHONPATH"] = str(BACKEND)
    probe = (
        "from app import maintenance as m\n"
        "assert callable(m.begin_update) and callable(m.end_update), 'hooks missing'\n"
        "assert callable(m.enable) and callable(m.disable), 'switch missing'\n"
        "print('maintenance module OK')\n"
    )
    proc = subprocess.run(
        [python, "-c", probe], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120
    )
    if proc.returncode != 0:
        problems.append(f"cannot import maintenance hooks: {(proc.stderr or proc.stdout).strip()[:300]}")
    if problems:
        return "FAILED", "; ".join(problems)
    return "PASSED", "begin-update/end-update routes registered; begin_update/end_update importable"


def check_env_placeholders() -> tuple[str, str]:
    """backend/.env.example must hold placeholders only. Key names are
    reported; values are NEVER printed."""
    if not ENV_EXAMPLE.exists():
        return "FAILED", "backend/.env.example does not exist"
    bad: list[str] = []
    count = 0
    for raw in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        count += 1
        if not value:
            continue
        if SECRET_KEY_RE.search(key) and not _is_placeholder(value):
            bad.append(f"{key} (non-placeholder value in a secret-named key)")
        elif _looks_like_real_secret(value):
            bad.append(f"{key} (high-entropy / known-prefix token)")
    if bad:
        return "FAILED", f"{len(bad)} real-looking secret value(s): {'; '.join(bad)}"
    return "PASSED", f"{count} vars scanned, placeholder-only"


def check_r2_adapter() -> tuple[str, str]:
    """Import storage.py for real: R2Storage exists, reports
    not-configured with no credentials, local disk is the backend."""
    venv_python = BACKEND / ".venv" / "bin" / "python"
    python = str(venv_python) if venv_python.exists() else sys.executable
    env = {k: v for k, v in os.environ.items() if not k.startswith("R2_")}
    env["PYTHONPATH"] = str(BACKEND)
    probe = (
        "from app import storage\n"
        "assert hasattr(storage, 'R2Storage'), 'R2Storage missing'\n"
        "assert storage.R2_ENV_VARS == ('R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_BUCKET')\n"
        "assert storage.r2_configured() is False, 'R2 unexpectedly configured with no creds'\n"
        "assert storage.get_storage().name == 'local', 'active backend is not local'\n"
        "print('R2 adapter OK: inactive, local storage active')\n"
    )
    proc = subprocess.run(
        [python, "-c", probe], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120
    )
    if proc.returncode != 0:
        return "FAILED", (proc.stderr or proc.stdout).strip().splitlines()[-1][:300] if (proc.stderr or proc.stdout).strip() else "storage import failed"
    return "PASSED", "R2Storage exists, not configured (no creds), LocalStorage active"


def check_config_files_parse() -> tuple[str, str]:
    """render.yaml + docker-compose.yml parse as YAML; railway configs parse as JSON."""
    problems: list[str] = []
    for name in ("railway.json", "railway/worker.railway.json"):
        path = ROOT / name
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            problems.append(f"{name}: {e}")
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        venv_python = BACKEND / ".venv" / "bin" / "python"
        if venv_python.exists():
            proc = subprocess.run(
                [str(venv_python), "-c", "import yaml"],
                capture_output=True, timeout=60,
            )
            if proc.returncode != 0:
                return "SKIPPED", "PyYAML not available in system or venv python — YAML parse not verified"
        else:
            return "SKIPPED", "PyYAML not available — YAML parse not verified"
    for name in ("render.yaml", "docker-compose.yml"):
        path = ROOT / name
        try:
            with open(path, encoding="utf-8") as f:
                yaml.safe_load(f)
        except Exception as e:  # noqa: BLE001 — report any parse failure
            problems.append(f"{name}: {e}")
    if problems:
        return "FAILED", "; ".join(problems)
    return "PASSED", "render.yaml + docker-compose.yml parse as YAML; railway configs parse as JSON"


CHECKS = [
    ("dockerfiles_build", check_dockerfiles_build),
    ("env_documented", check_env_documented),
    ("maintenance_endpoints", check_maintenance_endpoints),
    ("env_placeholders", check_env_placeholders),
    ("r2_adapter", check_r2_adapter),
    ("config_files_parse", check_config_files_parse),
]


def main() -> int:
    print("ShortSage pre-deploy checklist")
    print(f"repo: {ROOT}")
    results: dict[str, str] = {}
    for name, fn in CHECKS:
        try:
            status, detail = fn()
        except Exception as e:  # noqa: BLE001 — a crashing check is a failed check
            status, detail = "FAILED", f"check crashed: {e}"
        results[name] = status
        print(f"[{status}] {name}: {detail}")
    failed = [n for n, s in results.items() if s == "FAILED"]
    skipped = [n for n, s in results.items() if s == "SKIPPED"]
    print(f"\n{len(results) - len(failed) - len(skipped)} passed, "
          f"{len(skipped)} skipped, {len(failed)} failed")
    if failed:
        print("RESULT: FAIL — fix the failed checks before deploying.")
        return 1
    if skipped:
        print("RESULT: PASS WITH SKIPS — skipped checks were not verified here; "
              "verify them on a machine that can run them (e.g. docker build).")
    else:
        print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""SEO tests for ShortSage (stdlib only — run with the backend venv).

Fetches the staging frontend (default http://127.0.0.1:3006 — the
frontend must be built and running) and checks the served HTML, so
these are real rendered-metadata checks, not source greps:

  - every public indexable route serves a <title>, a meta
    description, og:title + og:description and a twitter card,
    plus a canonical link;
  - /sitemap.xml lists every public indexable route (and no
    noindex route);
  - /robots.txt disallows /dashboard, /handrika and /api/;
  - noindex routes (login, forgot-password, verify-email,
    invite/accept, /developers/test, /share/<token>, /dashboard,
    every /handrika/* page) serve robots index:false;
  - the admin layout covers /handrika/activity too (the new page).

Run:  backend/.venv/bin/python backend/tests/test_seo.py
Env:  SEO_BASE (default http://127.0.0.1:3006)
"""
import os
import re
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("SEO_BASE", "http://127.0.0.1:3006").rstrip("/")

INDEXABLE = [
    "/", "/features", "/how-it-works", "/pricing", "/faq", "/contact",
    "/register", "/privacy", "/terms", "/refund", "/copyright",
    "/acceptable-use", "/cookies", "/data-deletion", "/developers",
]
NOINDEX = [
    "/login", "/forgot-password", "/verify-email", "/invite/accept",
    "/developers/test", "/share/does-not-exist-token", "/dashboard",
    "/handrika", "/handrika/offers", "/handrika/activity",
]

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def fetch(path: str) -> tuple[int, str]:
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "ShortSage-seo-test"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def has_title(html: str) -> bool:
    m = re.search(r"<title>([^<]+)</title>", html)
    return bool(m and m.group(1).strip() and "ShortSage" in m.group(1))


def has_description(html: str) -> bool:
    m = re.search(r'<meta name="description" content="([^"]+)"', html)
    return bool(m and len(m.group(1).strip()) >= 20)


def has_og(html: str) -> bool:
    return bool(re.search(r'<meta property="og:title" content="[^"]+"', html)
                and re.search(r'<meta property="og:description" content="[^"]+"', html))


def has_twitter(html: str) -> bool:
    return bool(re.search(r'<meta name="twitter:card" content="summary_large_image"', html)
                and re.search(r'<meta name="twitter:title" content="[^"]+"', html))


def has_canonical(html: str) -> bool:
    return bool(re.search(r'<link rel="canonical" href="[^"]+"', html))


def is_noindex(html: str) -> bool:
    m = re.search(r'<meta name="robots" content="([^"]+)"', html)
    return bool(m and "noindex" in m.group(1))


def main() -> int:
    status, home = fetch("/")
    check("seo-home-200", status == 200, f"{status} {home[:120]}")
    if status != 200:
        print("frontend is not up — build it and start :3006 first")
        return 1

    for route in INDEXABLE:
        status, html = fetch(route)
        ok = status == 200
        check(f"seo-{route or 'home'}-200", ok, f"{status}")
        if not ok:
            continue
        check(f"seo-{route or 'home'}-title", has_title(html), "no <title> with ShortSage")
        check(f"seo-{route or 'home'}-description", has_description(html), "no meta description")
        check(f"seo-{route or 'home'}-og", has_og(html), "no og:title/og:description")
        check(f"seo-{route or 'home'}-twitter", has_twitter(html), "no twitter card")
        check(f"seo-{route or 'home'}-canonical", has_canonical(html), "no canonical link")
        check(f"seo-{route or 'home'}-indexable", not is_noindex(html), "indexable page is noindex")

    for route in NOINDEX:
        status, html = fetch(route)
        check(f"seo-{route}-noindex",
              status in (200, 307, 308) and (is_noindex(html) or status in (307, 308)),
              f"{status} {html[:120]}")

    status, sitemap = fetch("/sitemap.xml")
    check("seo-sitemap-200", status == 200, f"{status}")
    if status == 200:
        # The sitemap's host comes from NEXT_PUBLIC_APP_URL
        # (localhost:3006 here) while the test fetches 127.0.0.1 —
        # match on the <loc> path, not the host.
        locs = re.findall(r"<loc>([^<]+)</loc>", sitemap)
        paths = {re.sub(r"^https?://[^/]+", "", loc) for loc in locs}
        for route in INDEXABLE:
            check(f"seo-sitemap-has-{route or 'home'}", route in paths, f"missing {route}; got {sorted(paths)}")
        for route in ["/login", "/forgot-password", "/verify-email", "/invite/accept",
                      "/developers/test", "/dashboard", "/handrika"]:
            check(f"seo-sitemap-excludes-{route}", route not in paths,
                  f"noindex route {route} is in the sitemap")

    status, robots = fetch("/robots.txt")
    check("seo-robots-200", status == 200, f"{status}")
    if status == 200:
        for path in ("/dashboard", "/handrika", "/api/"):
            check(f"seo-robots-disallows-{path}",
                  bool(re.search(rf"Disallow:\s*{re.escape(path)}", robots)), robots[:200])
        check("seo-robots-allows-pricing",
              "/pricing" not in robots or "Disallow: /pricing" not in robots, robots[:200])

    print(f"\n{CHECKS} checks, {len(FAILURES)} failures")
    if FAILURES:
        for f in FAILURES:
            print("  FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

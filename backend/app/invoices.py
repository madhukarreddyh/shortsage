"""Invoices for ShortSage (durable system, worker W4).

One invoice row is created for EVERY successful payment — plan
purchase, top-up, and renewal — but ONLY after the payment has been
confirmed by a signature-verified Razorpay webhook (see the hook
points in razorpay_billing.py). An invoice is never created from a
client callback and never before verification.

SCHEMA (exact contract — table ``invoices``, created by W1's DDL
``backend/migrations/durable_v1_001.sql``; do not rename columns):
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    invoice_number TEXT UNIQUE NOT NULL,
    user_email TEXT NOT NULL,
    user_name TEXT,
    transaction_id TEXT,
    plan_slug TEXT,
    plan_name TEXT,
    billing_period TEXT,
    amount NUMERIC NOT NULL,          -- MAJOR units (799.00 = Rs 799)
    currency TEXT NOT NULL,           -- "INR" / "USD"
    start_date DATE,
    expiry_date DATE,
    status TEXT NOT NULL DEFAULT 'paid',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()

INVOICE NUMBERS — sequential per calendar year, ``SS-2026-0001``:
the next number is (max existing number for the year) + 1. There
is no multi-statement transaction over PostgREST, so the
transaction-safe part is the UNIQUE constraint on invoice_number
plus retry-on-conflict: if two writers pick the same number, one
insert gets a 409 (23505) and retries with a fresh max (up to 5
attempts). A duplicate number can therefore never be stored, and
the loser simply takes the next free number.

IDEMPOTENCY — a webhook replay (same transaction_id) must NEVER
create a second invoice: create_invoice() looks up transaction_id
first and returns the existing invoice (created=False) when one is
found. The webhook layer adds two more guards: Razorpay event ids
are deduped in razorpay_billing.handle_webhook, and period/order
grants are deduped there too, so the invoice call only runs when
minutes were actually granted for the first time.

STORE — REST-first, JSON fallback:
- When Supabase is configured (SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY
  or SUPABASE_SERVICE_KEY), rows live in the ``invoices`` table via
  PostgREST over HTTPS (service-role key, server-side only — never
  to the frontend). No direct Postgres (port 5432 is blocked).
- When Supabase is NOT configured (local dev / tests), rows live in
  a local JSON store (backend/data/invoices.json, overridable with
  SHORTSAGE_INVOICES_FILE), following the same store pattern as the
  rest of the billing code. The JSON store is a stand-in, not a
  second source of truth: once the DDL lands, the REST store is the
  only one that matters.
- If Supabase IS configured but the table does not exist yet, the
  REST call fails with PGRST205 and TableMissingError is raised
  (never silently swallowed): the webhook hook audits the failure
  and the payment grant still stands, so a missing table can never
  block a paying user. Tests report this state as BLOCKED-ON-DDL,
  never as PASS.

USER NAME — the Razorpay webhook payload carries no customer name
(notes hold only user_id + plan_id), so the hook passes
user_name=None unless the caller knows it. The invoice always
carries the email as the billed-to identity; user_name is stored
whenever a caller supplies it.

DELETION — there is deliberately NO delete path: no delete function
here, no DELETE route in main.py. Invoices are permanent records.
"""

import html as html_mod
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Store selection
# ---------------------------------------------------------------------------

DATA_DIR = (
    Path(os.environ["SHORTSAGE_INVOICES_DATA_DIR"])
    if os.environ.get("SHORTSAGE_INVOICES_DATA_DIR")
    else Path(__file__).resolve().parent.parent / "data"
)
INVOICES_PATH = (
    Path(os.environ["SHORTSAGE_INVOICES_FILE"])
    if os.environ.get("SHORTSAGE_INVOICES_FILE")
    else DATA_DIR / "invoices.json"
)

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SERVICE_KEY") or ""

MAX_NUMBER_RETRIES = 5


class InvoiceError(ValueError):
    """An invoice could not be created / read."""


class TableMissingError(InvoiceError):
    """Supabase is configured but the public.invoices table does not
    exist yet (PostgREST PGRST205) — the W1 DDL has not been run.
    Tests report this as BLOCKED-ON-DDL, never as PASS."""


def rest_configured() -> bool:
    """True when the REST store can be used."""
    return bool(SUPABASE_URL and SERVICE_KEY)


def store_kind() -> str:
    """'rest' when Supabase is configured, else 'json' (local stub)."""
    return "rest" if rest_configured() else "json"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _public(row: dict) -> dict:
    """Normalise one stored row to the API shape."""
    return {
        "id": row.get("id"),
        "invoice_number": row.get("invoice_number"),
        "user_email": row.get("user_email"),
        "user_name": row.get("user_name"),
        "transaction_id": row.get("transaction_id"),
        "plan_slug": row.get("plan_slug"),
        "plan_name": row.get("plan_name"),
        "billing_period": row.get("billing_period"),
        "amount": float(row.get("amount") or 0),
        "currency": row.get("currency"),
        "start_date": row.get("start_date"),
        "expiry_date": row.get("expiry_date"),
        "status": row.get("status") or "paid",
        "created_at": row.get("created_at"),
    }


def epoch_to_date(ts: int | None) -> str | None:
    """Epoch seconds -> 'YYYY-MM-DD' (UTC), or None."""
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).date().isoformat()


def format_day_month_year(value: str | None) -> str:
    """'2026-11-27' or an ISO timestamp -> '27/11/2026' (day/month/year)."""
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


def _parse_number_suffix(number: str, year: int) -> int:
    prefix = f"SS-{year}-"
    if isinstance(number, str) and number.startswith(prefix):
        try:
            return int(number[len(prefix):])
        except ValueError:
            return 0
    return 0


def _next_number(year: int, existing_numbers: list[str]) -> str:
    seq = max((_parse_number_suffix(n, year) for n in existing_numbers), default=0) + 1
    return f"SS-{year}-{seq:04d}"


# ---------------------------------------------------------------------------
# JSON fallback store (local dev / tests only)
# ---------------------------------------------------------------------------

def _load_json() -> dict:
    if INVOICES_PATH.exists():
        try:
            with open(INVOICES_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) and "invoices" in data else {"invoices": []}
        except (json.JSONDecodeError, OSError):
            return {"invoices": []}
    return {"invoices": []}


def _save_json(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = INVOICES_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, INVOICES_PATH)


def _json_find_by_transaction_id(transaction_id: str) -> dict | None:
    for row in _load_json()["invoices"]:
        if row.get("transaction_id") == transaction_id:
            return row
    return None


def _json_insert(row: dict) -> dict:
    store = _load_json()
    rows = store["invoices"]
    row = dict(row)
    row["id"] = max((int(r.get("id") or 0) for r in rows), default=0) + 1
    row["created_at"] = datetime.now(timezone.utc).isoformat()
    rows.append(row)
    _save_json(store)
    return row


# ---------------------------------------------------------------------------
# Supabase REST store (PostgREST over HTTPS, service-role key)
# ---------------------------------------------------------------------------

def _rest_client():
    """httpx client mirroring supabase_auth: trust_env=False (this
    VM's NO_PROXY list breaks httpx env parsing) + explicit proxy."""
    import httpx

    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(15.0), trust_env=False, proxy=proxy, verify=verify)


def _rest_headers(prefer: str | None = None) -> dict[str, str]:
    headers = {
        "apikey": SERVICE_KEY,
        "Authorization": f"Bearer {SERVICE_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    return headers


def _check_table_missing(payload) -> None:
    """Raise TableMissingError on a PGRST205 (unknown table)."""
    if isinstance(payload, dict) and payload.get("code") == "PGRST205":
        raise TableMissingError(
            "Table 'public.invoices' does not exist in the Supabase project yet "
            "(PGRST205) — run backend/migrations/durable_v1_001.sql first."
        )


def _rest_get(path: str, params: dict | None = None):
    with _rest_client() as client:
        resp = client.get(f"{SUPABASE_URL}{path}", headers=_rest_headers(), params=params or {})
    try:
        payload = resp.json()
    except Exception:
        payload = {}
    _check_table_missing(payload)
    if resp.status_code >= 400:
        raise InvoiceError(f"Supabase REST GET {path} failed ({resp.status_code}): {str(payload)[:200]}")
    return payload


def _rest_insert(row: dict) -> dict:
    """Insert one row; returns the stored row. Raises InvoiceError
    on a 409 unique conflict (caller retries with a fresh number)."""
    with _rest_client() as client:
        resp = client.post(
            f"{SUPABASE_URL}/rest/v1/invoices",
            headers=_rest_headers(prefer="return=representation"),
            json=row,
        )
    try:
        payload = resp.json()
    except Exception:
        payload = {}
    _check_table_missing(payload)
    if resp.status_code == 409:
        raise InvoiceError(f"Invoice number conflict (409): {str(payload)[:200]}")
    if resp.status_code >= 400:
        raise InvoiceError(f"Supabase REST insert failed ({resp.status_code}): {str(payload)[:200]}")
    if isinstance(payload, list) and payload:
        return payload[0]
    if isinstance(payload, dict) and payload:
        return payload
    return row


def _rest_find_by_transaction_id(transaction_id: str) -> dict | None:
    rows = _rest_get("/rest/v1/invoices", {
        "select": "*",
        "transaction_id": f"eq.{transaction_id}",
        "limit": "1",
    })
    if isinstance(rows, list) and rows:
        return rows[0]
    return None


def _rest_max_number_for_year(year: int) -> str | None:
    rows = _rest_get("/rest/v1/invoices", {
        "select": "invoice_number",
        "invoice_number": f"like.SS-{year}-*",
        "order": "invoice_number.desc",
        "limit": "1",
    })
    if isinstance(rows, list) and rows:
        return str(rows[0].get("invoice_number") or "") or None
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def create_invoice(*, user_email: str, user_name: str | None = None,
                   transaction_id: str, plan_slug: str | None = None,
                   plan_name: str | None = None, billing_period: str | None = None,
                   amount_major: float = 0.0, currency: str = "INR",
                   start_date: str | None = None, expiry_date: str | None = None,
                   kind: str = "purchase") -> dict:
    """Create one invoice, or return the existing one for the same
    transaction_id (idempotency — a webhook replay never creates a
    second invoice).

    amount_major is in MAJOR currency units (799.00 = Rs 799).
    kind ('purchase' | 'renewal' | 'topup') is for logging only —
    the invoices table has no kind column.
    Returns {"invoice": <public row>, "created": bool}.
    Raises TableMissingError when the REST store is configured but
    the table does not exist yet; InvoiceError on other store
    failures. Never logs a key."""
    email = (user_email or "").strip().lower()
    txn = (transaction_id or "").strip()
    if not email or "@" not in email:
        raise InvoiceError("create_invoice needs a user email.")
    if not txn:
        raise InvoiceError("create_invoice needs a transaction_id.")
    if amount_major is None or float(amount_major) <= 0:
        raise InvoiceError("create_invoice needs a positive amount.")
    currency = (currency or "INR").strip().upper()
    year = date.today().year

    if rest_configured():
        existing = _rest_find_by_transaction_id(txn)
        if existing is not None:
            return {"invoice": _public(existing), "created": False}
        last_error: Exception | None = None
        for _attempt in range(MAX_NUMBER_RETRIES):
            top = _rest_max_number_for_year(year)
            number = _next_number(year, [top] if top else [])
            row = {
                "invoice_number": number,
                "user_email": email,
                "user_name": user_name,
                "transaction_id": txn,
                "plan_slug": plan_slug,
                "plan_name": plan_name,
                "billing_period": billing_period,
                "amount": round(float(amount_major), 2),
                "currency": currency,
                "start_date": start_date,
                "expiry_date": expiry_date,
                "status": "paid",
            }
            try:
                stored = _rest_insert(row)
                return {"invoice": _public(stored), "created": True}
            except InvoiceError as e:
                last_error = e
                if "409" not in str(e):
                    raise
                continue  # number taken by a concurrent writer — retry
        raise InvoiceError(f"Could not allocate an invoice number after {MAX_NUMBER_RETRIES} tries: {last_error}")

    # JSON fallback (no Supabase configured — local dev / tests).
    existing = _json_find_by_transaction_id(txn)
    if existing is not None:
        return {"invoice": _public(existing), "created": False}
    store = _load_json()
    rows = store["invoices"]
    for _attempt in range(MAX_NUMBER_RETRIES):
        number = _next_number(year, [r.get("invoice_number") or "" for r in rows])
        if any(r.get("invoice_number") == number for r in rows):
            continue
        row = {
            "invoice_number": number,
            "user_email": email,
            "user_name": user_name,
            "transaction_id": txn,
            "plan_slug": plan_slug,
            "plan_name": plan_name,
            "billing_period": billing_period,
            "amount": round(float(amount_major), 2),
            "currency": currency,
            "start_date": start_date,
            "expiry_date": expiry_date,
            "status": "paid",
        }
        stored = _json_insert(row)
        return {"invoice": _public(stored), "created": True}
    raise InvoiceError(f"Could not allocate an invoice number after {MAX_NUMBER_RETRIES} tries.")


def list_for_user(user_email: str, limit: int = 50, offset: int = 0) -> list[dict]:
    """The signed-in user's own invoices, newest first."""
    email = (user_email or "").strip().lower()
    if rest_configured():
        rows = _rest_get("/rest/v1/invoices", {
            "select": "*",
            "user_email": f"eq.{email}",
            "order": "created_at.desc",
            "limit": str(max(1, min(int(limit), 200))),
            "offset": str(max(0, int(offset))),
        })
        return [_public(r) for r in rows] if isinstance(rows, list) else []
    rows = [r for r in _load_json()["invoices"] if (r.get("user_email") or "").lower() == email]
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return [_public(r) for r in rows[offset:offset + max(1, min(int(limit), 200))]]


def get_for_user(user_email: str, invoice_number: str) -> dict | None:
    """One of the user's own invoices by number, or None (also None
    when the invoice belongs to someone else — callers return 404
    either way so existence never leaks across users)."""
    email = (user_email or "").strip().lower()
    number = (invoice_number or "").strip()
    if rest_configured():
        rows = _rest_get("/rest/v1/invoices", {
            "select": "*",
            "invoice_number": f"eq.{number}",
            "limit": "1",
        })
        if isinstance(rows, list) and rows:
            row = rows[0]
            if (row.get("user_email") or "").lower() == email:
                return _public(row)
        return None
    for r in _load_json()["invoices"]:
        if r.get("invoice_number") == number and (r.get("user_email") or "").lower() == email:
            return _public(r)
    return None


def list_all(limit: int = 100, offset: int = 0) -> list[dict]:
    """Every invoice, newest first — admin only (enforced by the route)."""
    if rest_configured():
        rows = _rest_get("/rest/v1/invoices", {
            "select": "*",
            "order": "created_at.desc",
            "limit": str(max(1, min(int(limit), 500))),
            "offset": str(max(0, int(offset))),
        })
        return [_public(r) for r in rows] if isinstance(rows, list) else []
    rows = list(_load_json()["invoices"])
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return [_public(r) for r in rows[offset:offset + max(1, min(int(limit), 500))]]


# ---------------------------------------------------------------------------
# Printable invoice (HTML download — no PDF library in the venv, so a
# clean print-CSS page is the download format; the user prints / saves
# it as PDF from the browser. See the W4 report.)
# ---------------------------------------------------------------------------

def render_invoice_html(invoice: dict) -> str:
    """A clean printable HTML invoice (print CSS included). Amounts
    are rendered from the stored major-unit amount; the date is
    shown day/month/year."""
    inv = _public(invoice)
    currency_symbol = {"INR": "₹", "USD": "$"}.get((inv.get("currency") or "INR").upper(), "")
    amount = f"{currency_symbol}{inv['amount']:,.2f} {(inv.get('currency') or '')}"
    name = inv.get("user_name") or inv.get("user_email") or "—"
    esc = html_mod.escape
    period = (inv.get("billing_period") or "—").replace("-", " ").title()
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Invoice {esc(str(inv.get('invoice_number') or ''))} — ShortSage</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; color: #111; margin: 40px; }}
  h1 {{ font-size: 28px; margin: 0; }} .sub {{ color: #555; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: 24px; }}
  th, td {{ border: 1px solid #ccc; padding: 10px 12px; text-align: left; font-size: 15px; }}
  th {{ background: #f2f2f2; }}
  .total td {{ font-weight: 700; }}
  .meta {{ margin-top: 16px; line-height: 1.6; }}
  .foot {{ margin-top: 32px; color: #555; font-size: 13px; }}
  @media print {{ body {{ margin: 0; }} .noprint {{ display: none; }} }}
</style></head><body>
<h1>ShortSage</h1><p class="sub">Invoice</p>
<div class="meta">
  <div><strong>Invoice number:</strong> {esc(str(inv.get('invoice_number') or ''))}</div>
  <div><strong>Date:</strong> {esc(format_day_month_year(inv.get('created_at')))}</div>
  <div><strong>Status:</strong> {esc((inv.get('status') or 'paid').upper())}</div>
  <div><strong>Billed to:</strong> {esc(str(name))}</div>
  <div><strong>Email:</strong> {esc(str(inv.get('user_email') or ''))}</div>
  <div><strong>Transaction ID:</strong> {esc(str(inv.get('transaction_id') or ''))}</div>
</div>
<table><tr><th>Description</th><th>Billing period</th><th>Start</th><th>Expiry</th><th>Amount</th></tr>
<tr><td>{esc(str(inv.get('plan_name') or inv.get('plan_slug') or '—'))}</td>
<td>{esc(period)}</td>
<td>{esc(format_day_month_year(inv.get('start_date')))}</td>
<td>{esc(format_day_month_year(inv.get('expiry_date')))}</td>
<td>{esc(amount)}</td></tr>
<tr class="total"><td colspan="4">Total paid</td><td>{esc(amount)}</td></tr>
</table>
<p class="foot">Thank you for using ShortSage. Questions about this invoice? Write to shortsage.app@gmail.com.<br>
This invoice was generated automatically after a verified payment. ShortSage — AI video repurposing.</p>
<p class="noprint"><button onclick="window.print()">Print / save as PDF</button></p>
</body></html>"""

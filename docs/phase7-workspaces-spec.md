# ShortSage Phase 7 — Team Workspaces: Build Spec

> SPEC ONLY — written 2026-11-25. No backend or frontend code was changed
> for this spec, nothing was committed, pushed or deployed.
>
> One-line definition: a workspace is a shared room for a team. Projects,
> processing minutes, brand kit and social accounts are shared inside it.
>
> Every claim about current behaviour is grounded in the code as it stands
> on 2026-11-25 (`backend/app/plans.py`, `usage_limits.py`,
> `subscriptions.py`, `projects.py`, `main.py`, `admin_audit.py`,
> `signed_urls.py`, `referrals.py`, `devices.py`, `rate_limits.py`,
> `topups.py`, `brandkit.py`, `connections.py`, `email.py`,
> `docs/ARCHITECTURE.md` sections D / Rate limits / Security hardening).
> Anything that could not be decided from the code is marked **OPEN** in
> §11 — it is flagged, not invented.

## 0. Decisions this spec locks in

- **Server-only rule (standing):** amounts, balances, plans, limits and
  roles are always resolved server-side, never trusted from the frontend.
  The frontend only displays what the server returns. Every workspace
  check in this spec runs in `backend/app/workspaces.py` or in the
  endpoint, under the same lock discipline as `usage_limits.py`.
- **One shared weekly pool per workspace (§4), not one pool per member.**
  The pool is the OWNER's plan weekly limit, on the OWNER's
  billing-anchored week.
- **Seat defaults (admin-configurable, §1.5):** Free 1 (personal only),
  Creator 2, Studio Pro 5, Business unlimited (`None`).
- **SSO is NOT in scope for Phase 7** (§11).
- **No provider or model names in any user-facing copy.** UI copy uses
  "ShortSage" only. Backend code, logs and admin pages may keep technical
  labels, exactly as the 2026-11-25 branding rule already requires.
- **No emojis in UI copy.** Plain, simple language everywhere.
- **JSON stores first, Postgres later.** Like every other Phase 7 module
  (`referrals.py`, `devices.py`, `topups.py`), workspaces ship on JSON
  stores under `backend/data/`. The production Postgres mapping is an
  **OPEN** point (§11.1), not something this spec designs.
- **Local-dev identity is unchanged:** `_identity_email()` in
  `backend/app/main.py` (Bearer token wins; `X-User-Email` header only
  when no Supabase keys are configured). Workspace code never reads the
  header directly — it always takes the email from `_identity_email()`.

---

## 1. Data model

### 1.1 New module and stores

New module: `backend/app/workspaces.py`. It owns all workspace state and
all permission helpers. `main.py` only wires routes to it, exactly as it
does for `referrals.py` / `devices.py` / `topups.py`.

Env override (None-aware form — never `Path(os.environ.get("X", "")) or
fallback`, because `Path("")` is truthy; see `referrals.py`):

```python
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_WORKSPACES_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
```

Store files (all under that data dir):

| File | Contents |
|---|---|
| `workspaces.json` | `{"workspaces": {id: workspace}, "members": {workspace_id: [member, ...]}}` — members kept inside the same file as their workspace so a workspace read is one load, like `referrals.json` keeps codes + users + records together. |
| `workspace_invites.json` | `{"invites": [invite, ...]}` |
| `workspace_share_links.json` | `{"links": [share_link, ...]}` |
| `workspace_migration.json` | Migration log + rollback flag (§8). |
| `workspaces_audit.log` | JSON-lines audit log for workspace events (§9). Read by `admin_audit.list_combined()` under the new source `"workspaces"`. |

Save pattern (copy `referrals.py` / `devices.py` exactly): module-level
`threading.RLock` named `_LOCK`; `_load()` / `_save()` with
`DATA_DIR.mkdir(parents=True, exist_ok=True)`, write to
`path.with_suffix(".tmp")`, `os.replace(tmp, path)`. All
check-then-act sequences (seat check + member add, cap check + reserve,
invite accept) happen under one `_LOCK` hold, the way
`usage_limits.check_and_reserve()` holds its lock for check-then-reserve.
Audit writes never raise and never break the request (copy
`admin_audit.log_admin_event()`).

IDs: `ws_` + 12 hex chars (`secrets.token_hex(6)` — same shape as
referral record ids / ledger ids, e.g. `ws_9f2c41a0b7e3`). Member rows
are keyed by lower-cased email, never by display name. All emails are
lower-cased and stripped on write, everywhere.

### 1.2 Workspace record (`workspaces.json["workspaces"][id]`)

```json
{
  "id": "ws_9f2c41a0b7e3",
  "name": "Acme Films",
  "kind": "team",
  "owner_email": "owner@example.com",
  "status": "active",
  "seat_limit_override": null,
  "created_at": "2026-11-25T10:00:00+00:00",
  "updated_at": "2026-11-25T10:00:00+00:00",
  "created_by_migration": false
}
```

| Field | Type | Rule |
|---|---|---|
| `id` | string | `ws_` + 12 hex. Never reused. |
| `name` | string | 1–100 chars, stripped. Owner/Admin may rename. Must be unique per owner only — two different owners may both have a workspace called "Team". No global uniqueness check. |
| `kind` | `"personal"` \| `"team"` | `personal` = the migration-created workspace (§8). A personal workspace can never be deleted, can never have more than 1 member, and can never receive invites (invite create on it is 422 `PERSONAL_WORKSPACE`). A personal workspace becomes a `team` workspace the moment its owner upgrades to a plan with seats > 1 — no, it does not: `kind` never changes. A Free user simply cannot invite (seat limit 1 blocks it, §1.5). `kind` exists only so the UI can label the personal room and so delete/migration logic can find it. |
| `owner_email` | string (lower-case) | The billing owner. The pool, the week anchor, the plan gates and the storage limit all resolve from this email (§4, §5). Ownership moves only via `POST /api/workspaces/{id}/transfer` (§3). |
| `status` | `"active"` \| `"revoked"` \| `"deleted"` | `revoked` = platform admin revoked it (§9): members lose access immediately, projects are frozen (read-only, no new jobs), nothing is deleted. `deleted` = owner deleted it: projects + files are gone (§5.4). A `deleted` workspace row is kept as a tombstone (name + owner + deleted_at) for the audit trail; its members, invites and share links are removed. |
| `seat_limit_override` | int ≥ 1 \| `None` | `None` (default) = use the owner's plan `seats`. An int set by a platform admin overrides the plan value for this workspace only. It may be lower than the plan value (e.g. a Business workspace capped at 10) or higher. It is admin-only; workspace owners never see or set it. Stored here, not in `plans.py`, because it is per-workspace, not per-plan. |
| `created_at` / `updated_at` | ISO UTC | `updated_at` changes on rename, transfer, revoke, restore, seat-override change. |
| `created_by_migration` | bool | `true` only for §8 personal workspaces. The rollback endpoint (§8.3) only ever touches rows with this flag. |

There is deliberately **no stored `plan_slug`** on the workspace. The
plan is always resolved live from the owner via
`subscriptions.effective_plan(owner_email)` — the same rule as
`POST /api/projects`, which records the plan from the user's
subscription, never from the request body. A stored copy would go
stale on every upgrade, downgrade and admin plan change.

### 1.3 Member record (`workspaces.json["members"][workspace_id]` — list)

```json
{
  "email": "editor@example.com",
  "role": "editor",
  "can_post_social": false,
  "cap_minutes": 20.0,
  "status": "active",
  "invited_by": "owner@example.com",
  "joined_at": "2026-11-25T10:05:00+00:00",
  "removed_at": null,
  "removed_by": null
}
```

| Field | Type | Rule |
|---|---|---|
| `email` | string (lower-case) | One row per email per workspace. Re-inviting a removed member creates a fresh row; the old row is kept with `status: "removed"` for audit, never resurrected. |
| `role` | `"owner"` \| `"admin"` \| `"editor"` \| `"viewer"` | Exactly one `owner` row per workspace, always `owner_email`. The owner row's role can never be changed by the role endpoint — ownership moves only via transfer (§3). |
| `can_post_social` | bool, default `false` | The per-member social-posting permission. Independent of role: an Editor with `false` cannot publish; a Viewer with `true` still cannot publish (Viewers cannot publish at all, §2). Only Owner/Admin may change it. Defaults to `false` on invite accept, even if the invite carried `true` — no: the invite carries the value and accept copies it verbatim (§6). The default on invite *create* is `false` when the field is omitted. |
| `cap_minutes` | float ≥ 0 \| `None` | Per-member weekly cap in processing minutes (§4.3). `None` = no cap, only the shared pool limits the member. Owner/Admin only. The owner's own row may also carry a cap (an owner can cap themselves — allowed, the check applies to everyone including the owner). |
| `status` | `"active"` \| `"removed"` | Removed members lose all access immediately. Their ledger rows, projects and audit entries stay. |
| `invited_by` / `joined_at` | string / ISO UTC | Audit facts. `joined_at` is the accept time, not the invite time. |
| `removed_at` / `removed_by` | ISO UTC \| `None` / string \| `None` | Set on removal. |

Seat accounting: **seats used = count of `active` member rows**
(including the owner). A pending invite does NOT take a seat — it
takes one only when accepted (§6). This is the only reading that
keeps "accepting takes a seat" true without stranding seats on
invites nobody ever accepts.

### 1.4 Invite record (`workspace_invites.json["invites"]` — list)

```json
{
  "id": "inv_4d8f2a91c6e5",
  "workspace_id": "ws_9f2c41a0b7e3",
  "email": "new@example.com",
  "role": "editor",
  "can_post_social": false,
  "token_hash": "sha256 hex — never the raw token",
  "status": "pending",
  "invited_by": "owner@example.com",
  "created_at": "2026-11-25T10:00:00+00:00",
  "expires_at": "2026-12-02T10:00:00+00:00",
  "accepted_at": null,
  "revoked_at": null,
  "revoked_by": null,
  "resent_count": 0,
  "last_sent_at": "2026-11-25T10:00:00+00:00"
}
```

| Field | Rule |
|---|---|
| `id` | `inv_` + 12 hex. |
| `workspace_id` / `email` / `role` / `can_post_social` | As invited. `role` is `admin` \| `editor` \| `viewer` only — inviting someone as `owner` is 422 (`CANNOT_INVITE_OWNER`). |
| `token_hash` | SHA-256 hex of the raw token. The raw token exists only in the accept URL emailed to the invitee and, for the unit tests, in the return value of the internal `create_invite()` function (§6.4). It is never stored, never logged, never returned by any HTTP response. Lookup is by hash: hash the presented token, compare with `hmac.compare_digest`. |
| `status` | `"pending"` \| `"accepted"` \| `"revoked"` \| `"expired"`. `expired` is written lazily: a pending invite past `expires_at` is treated as expired on read, and the status is flipped to `expired` (persisted) the first time it is seen — the same lazy pattern as `usage_limits` pruning stale snapshots. There is no cron job anywhere in ShortSage; nothing here adds one. |
| `expires_at` | `created_at` + 7 days. Fixed, not configurable in v1. |
| `resent_count` / `last_sent_at` | Resend (§3, §6.5) — decided 2026-11-26: a pending, unexpired invite is re-sent with the SAME token and link (no new token, no extended expiry); a resend of an accepted or expired invite mints a FRESH token (new `token_hash`/`token_enc`, status back to `pending`, fresh `expires_at` = now + 7 days) and the old link stops working. A resend of a revoked invite is 409. |

Uniqueness: at most one `pending` invite per (workspace, email). Creating
a second one while the first is pending is 409 `INVITE_ALREADY_PENDING`
(the inviter should resend instead).

### 1.5 Share-link record (`workspace_share_links.json["links"]` — list)

```json
{
  "id": "sl_7b1e9c04a2f6",
  "workspace_id": "ws_9f2c41a0b7e3",
  "project_id": "proj_abc123",
  "token_hash": "sha256 hex — never the raw token",
  "created_by": "owner@example.com",
  "created_at": "2026-11-25T10:00:00+00:00",
  "expires_at": "2026-12-02T10:00:00+00:00",
  "revoked_at": null,
  "revoked_by": null,
  "view_count": 0,
  "last_viewed_at": null
}
```

| Field | Rule |
|---|---|
| `id` | `sl_` + 12 hex. |
| `project_id` | The shared project. Must belong to `workspace_id` — a mismatch is 422 at create time (the endpoint looks the project up and checks its `workspace_id`). One project may have many active links (e.g. one per client). |
| `token_hash` | SHA-256 hex, same rules as invites. The public URL is `{APP_URL}/share/{raw_token}`. |
| `expires_at` | Required. Default 7 days when omitted, max 30 days — a larger value is 422 `SHARE_EXPIRY_TOO_LONG`. There is no permanent share link in v1. |
| `view_count` / `last_viewed_at` | Incremented on each successful `GET /api/share/{token}`. Visible to workspace members on the link list. This is a view counter, not analytics — no IP, no user agent, no identity is recorded for anonymous viewers. |

### 1.6 `plans.py` `seats` change

Current state (verified in `backend/app/plans.py`): `seats: int =
Field(default=1, ge=1)` on `Plan` (line ~379), on `PlanCreate`
(~640), and `seats: int | None = Field(default=None, ge=1)` on
`PlanUpdate` (~692). Seed values are starter 1, creator 1,
studio-pro 1, enterprise 5. The admin plans page
(`frontend/src/app/handrika/plans/page.tsx`) already edits `seats`
as a number ≥ 1, and `frontend/src/lib/api.ts` types it as
`seats: number`.

Change, in all three models:

```python
seats: int | None = Field(default=1, ge=1)   # Plan, PlanCreate
seats: int | None = Field(default=None, ge=1) # PlanUpdate (unchanged shape)
```

`None` means unlimited seats. `0` is never valid (422 via `ge=1` —
`None` is the only way to say unlimited).

Seed values in `_SEED` become: starter **1**, creator **2**,
studio-pro **5**, enterprise **`None`**.

Migration of stored `plans.json` values — follow the existing
`seed_plans()` pattern, which migrates a stored limit ONLY when it
still equals the old spec value and never overwrites an admin edit
(see `_LIMIT_SEED_PREVIOUS` in `plans.py`):

- Add `_SEAT_SEED_PREVIOUS = {"starter": 1, "creator": 1,
  "studio-pro": 1, "enterprise": 5}`.
- In `seed_plans()`, for each stored plan: if `plan.seats` equals the
  old seed value for its slug AND differs from the new seed value,
  set it to the new seed value. Concretely: creator 1 → 2,
  studio-pro 1 → 5, enterprise 5 → `None`, starter 1 → 1 (no change).
- A stored value that is anything else (e.g. an admin set creator to
  3, or enterprise to 10) is an admin choice and is kept untouched.
- `_migrate_plan_dict()` also backfills a missing `seats` key from
  the per-slug new seed (a plan written before `seats` existed gets
  the new default for its slug; unknown slugs get 1).
- `PlanUpdate` semantics with `exclude_unset=True` (already the
  pattern in `update_plan()`): an explicitly sent `"seats": null`
  sets unlimited; an omitted `seats` leaves the value alone. This
  must be covered by a test, because `None` now means two things in
  two places (absent vs. unlimited) and `exclude_unset` is what
  separates them.

Frontend follow-on (spec only, no code here): `api.ts` `Plan.seats`
becomes `number | null`; the admin plans page input must accept an
empty value meaning unlimited (display "Unlimited", never 0); the
pricing compare table (`CompareTable.tsx`, which already renders
`p.seats > 1 ? ... : '1 seat'`) must render `null` as "Unlimited
seats". The public plan response keeps `seats` visible — it is not a
hidden/safety field.

Seat-limit resolution (single function, server-side only):

```python
def seat_limit_for(workspace: dict) -> int | None:
    # 1. workspace["seat_limit_override"] when not None (admin override wins)
    # 2. effective_plan(workspace["owner_email"]).seats
```

A workspace whose owner is on a disabled plan keeps its seats — the
disabled-plan gate lives at payment-order creation (`payments.py`),
and `subscriptions.set_plan()` may still assign a disabled plan as
an admin override, so seat resolution must never treat a disabled
plan as seatless.

### 1.7 What does NOT get a new store

- **Brand kit:** no new store. `brandkit.py` keeps one store,
  `brandkit.json` (env `SHORTSAGE_BRANDKIT_DATA_DIR`), but the record
  gains a `"workspaces": {workspace_id: {...}}` section beside the
  existing per-user section. A workspace brand kit has exactly the
  same shape as a user brand kit (logos, fonts, templates,
  intro/outro). Files for a workspace live under
  `backend/data/brandkit/ws_<sha256(workspace_id)>/`, mirroring the
  existing `backend/data/brandkit/<sha256(email)>/` layout. Limits
  resolve from the OWNER's plan (`brandkit_max_logos` etc.), never
  from the acting member's plan.
- **Social connections:** no new module. `connections.py` keeps
  per-user files `backend/data/connections/<sha256(email)>.json`
  (0600, dir 0700, Fernet-encrypted tokens via
  `SHORTSAGE_TOKEN_ENCRYPTION_KEY` or the generated `.token_key`
  file). A workspace connection lives in
  `backend/data/connections/ws_<sha256(workspace_id)>.json` with the
  same provider-record shape plus `shared_by` (email that connected
  it) and `connected_at`. The encryption key handling is reused
  unchanged — workspace files use the same `get_encryption_key()`.
  **BUILT 2026-11-26 (§11.5 resolved):** the workspace connect flow
  is wired end to end — `GET /api/workspaces/{id}/connections`
  (any member may read, tokens never returned),
  `GET .../connections/{provider}/auth-url` (Owner/Admin only),
  `POST .../connections/youtube/exchange`,
  `POST .../connections/tiktok/exchange`,
  `POST .../connections/meta/exchange` +
  `POST .../connections/meta/select-page`,
  `DELETE .../connections/{provider}`, and
  `GET .../connections/tiktok/creator-info`. YouTube/TikTok use the
  code-paste flow (the member opens the consent URL and pastes the
  code); Meta redirects back to the workspace page with
  `?code=...&state=...`, and the one-time state is bound to
  (member, workspace) (`meta_oauth.issue_state_for_workspace` /
  `consume_state_for_workspace`, 10-minute single-use), so a state
  issued for one workspace can never connect an account to another
  workspace or to a personal account. The workspace page has a
  Connected accounts section (team workspaces only; Owner/Admin
  connect/disconnect, every member reads), and the project publish
  form names the real workspace account. A workspace publish never
  uses a member's personal connection, and a personal publish never
  uses a workspace connection — the publish execution path
  (`publish_jobs._default_uploader`, per-platform
  `*_as_workspace` uploaders) dispatches workspace jobs only
  through the workspace connection and fails honestly (501 naming
  the workspace) when none is connected.
- **Ledger / buckets:** no new files. Ledger rows gain fields (§4.2);
  top-up buckets gain a workspace owner key (§4.4).

---

## 2. Permission matrix

Roles: **Owner** (full control incl. billing + members),
**Admin** (billing + members, but not ownership),
**Editor** (edit + publish, where publishing also needs
`can_post_social`), **Viewer** (view only).

"Billing" in this matrix means: view the workspace usage and the
owner's plan, buy top-up minutes for the workspace (§4.4), and see
top-up history. It does NOT mean changing the owner's subscription,
payment method or plan — those stay on the owner's own account
(`subscriptions.py`, payments) and no member, not even a workspace
Admin, can touch them. "Manage social connections" means connect /
disconnect a workspace social account. "Publish" means posting a
rendered clip to a connected account.

| Action | Owner | Admin | Editor | Viewer |
|---|---|---|---|---|
| Create workspace | any signed-in user (limit §11.4) | — | — | — |
| View workspace (name, members, usage) | yes | yes | yes | yes |
| Rename workspace | yes | yes | no | no |
| Delete workspace | yes | no | no | no |
| Transfer ownership | yes | no | no | no |
| Invite members | yes | yes | no | no |
| List / resend / revoke invites | yes | yes | no | no |
| Remove members | yes | yes, except cannot remove the Owner and cannot remove another Admin | no | no |
| Change a member's role | yes | yes, except cannot grant Owner, cannot change the Owner, cannot change another Admin | no | no |
| Set / change per-member caps | yes | yes | no | no |
| Set / change `can_post_social` | yes | yes | no | no |
| Create project in workspace | yes | yes | yes | no |
| View project / clips / analysis | yes | yes | yes | yes |
| Edit project (rename, highlights, clip duration, captions) | yes | yes | yes | no |
| Analyze project | yes | yes | yes | no |
| Render clips | yes | yes | yes | no |
| Delete project | yes | yes | no | no |
| Manage brand kit (logos, fonts, templates) | yes | yes | no | no |
| Manage social connections (connect / disconnect) | yes | yes | no | no |
| Publish / schedule a clip | yes, needs `can_post_social` | yes, needs `can_post_social` | yes, needs `can_post_social` | no |
| View billing / usage / top-up history | yes | yes | no | no |
| Buy top-up minutes for the workspace | yes | yes | no | no |
| Create / list / revoke share links | yes | yes | no | no |
| Leave workspace (remove self) | no — Owner must transfer first (409 `OWNER_MUST_TRANSFER`) | yes | yes | yes |
| Revoke workspace (platform admin only) | — | — | — | — |

Notes that the matrix alone does not show:

- **Owner is not a role you can be granted.** The `owner` role exists
  only on the owner's member row. `PATCH .../members/{email}/role`
  with `role: "owner"` is 422.
- **Admin cannot touch the Owner or another Admin.** Removing or
  demoting another Admin is 403 `CANNOT_MANAGE_ADMIN`. Only the Owner
  manages Admins. An Admin CAN remove Editors and Viewers, and CAN
  promote an Editor/Viewer to Admin.
- **A member cannot change their own role, cap or posting
  permission.** Self-targeted `PATCH .../members/{own-email}` for
  role/cap/`can_post_social` is 403, even for the Owner (the Owner
  changes their own cap only via transfer — no: the Owner may set
  their own cap, §1.3, but may not change their own role; the
  endpoint distinguishes the fields, and role changes on self are
  403 while cap changes on self are allowed for Owner/Admin).
- **Viewer can view, nothing else.** "View" includes project pages,
  clips, analysis, brand kit (read-only) and the workspace member
  list. It excludes usage/billing (§4.5 shows what `GET /api/usage`
  returns a Viewer: 403).
- **Every write is re-checked server-side.** The frontend hides
  buttons by role; the endpoint is the real gate, exactly as plan
  gates are enforced server-side today (`validate_clip_count`,
  ratio gates). A Viewer calling `POST .../analyze` with a forged
  body gets 403, not a silent downgrade.
- **Revoked workspace:** all rows of the matrix become "no" for
  members (even the Owner) until a platform admin restores it.
  Reads return 403 `WORKSPACE_REVOKED`.
- **Non-members get 404, not 403, on workspace-scoped reads.**
  Asking for a workspace you are not a member of answers 404
  `Workspace not found` — the same "don't confirm it exists" rule
  as `_check_clip_owner`, which 403s only when the project is known
  to belong to another account. For workspaces the spec chooses 404
  for any non-member access (read or write), because workspace names
  and membership are team-private. The exception: a platform admin
  (admin session) may read any workspace (§9).

---

## 3. API route list

Auth column: **user** = `_identity_email()` (Bearer token, or
local-dev `X-User-Email` fallback); **admin** = `require_admin()`
(cookie-only admin session, §`main.py:343`). Every user route
resolves membership server-side via
`workspaces.require_member(workspace_id, email, min_role)` — a
helper that raises 404 for non-members and 403 for insufficient
role, so endpoints stay one line. Error codes below are the
`detail` strings the endpoint returns (plain language, no emojis).

Common errors on every workspace route: 401 not signed in;
404 workspace not found (non-member, or unknown id);
403 `WORKSPACE_REVOKED` on a revoked workspace (members only);
422 validation errors as noted. `workspace_id` in paths is the
`ws_...` id, validated against `^ws_[0-9a-f]{12}$` before lookup
(an invalid shape is 404, never a 500).

### 3.1 Workspace CRUD + membership

| Method + path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `POST /api/workspaces` | user | `{"name": "..."}` (1–100 chars) | 201 `Workspace` (§3.6) with `my_role: "owner"`, `seats_used: 1`, `seat_limit` | 422 empty/too-long name |
| `GET /api/workspaces` | user | — | `{"workspaces": [WorkspaceSummary...]}` — every workspace the caller is an active member of, personal first, then by `updated_at` desc. Each item: id, name, kind, my_role, seats_used, seat_limit, owner_email, member_count | — |
| `GET /api/workspaces/{id}` | user | — | 200 `Workspace` + `members` (see §3.6) | 404 non-member |
| `PATCH /api/workspaces/{id}` | user, Owner/Admin | `{"name": "..."}` | 200 updated `Workspace` | 403 role; 422 bad name |
| `DELETE /api/workspaces/{id}` | user, Owner | `{"confirm": true}` required in body (destructive-action confirm, per the user's standing rule: confirm once with consequences plain) | 200 `{"detail": "Workspace deleted, including its projects and files. This cannot be undone."}` | 403 non-Owner; 422 missing confirm; 409 `PERSONAL_WORKSPACE_DELETE` (personal workspace cannot be deleted); 409 `WORKSPACE_NOT_EMPTY` is NOT used — delete removes projects, see §5.4 |
| `GET /api/workspaces/{id}/summary` | user, any member | — | 200 bundled summary (§3.7) — the one-call page load (§3.8) | 404 non-member |
| `POST /api/workspaces/{id}/transfer` | user, Owner | `{"new_owner_email": "..."}` — must be an active Admin member of the workspace | 200 `Workspace` with new owner; old owner becomes Admin | 403 non-Owner; 422 unknown/not-a-member email; 409 `NEW_OWNER_NOT_ADMIN` (promote them to Admin first); 409 `PERSONAL_WORKSPACE_TRANSFER` |
| `POST /api/workspaces/{id}/leave` | user, any member | — | 200 `{"detail": "You left the workspace."}` | 409 `OWNER_MUST_TRANSFER` for the Owner; 409 `LAST_MEMBER` (cannot leave a personal workspace — it always has its owner) |

`Workspace` shape (§3.6): `{"id", "name", "kind", "owner_email",
"status", "seat_limit": int | null, "seats_used": int,
"my_role": "owner"|"admin"|"editor"|"viewer",
"my_cap_minutes": float | null, "my_can_post_social": bool,
"created_at", "updated_at"}`. `seat_limit` is resolved by
`seat_limit_for()` (§1.6) — the server computes it, the client never
does.

### 3.2 Members

| Method + path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/workspaces/{id}/members` | user, any member | — | `{"members": [Member...]}` — active members first (Owner, Admins, Editors, Viewers), then removed rows only when `?include_removed=true` (Owner/Admin only) | 404 non-member; 403 `include_removed` as non-Owner/Admin |
| `PATCH /api/workspaces/{id}/members/{email}/role` | user, Owner/Admin | `{"role": "admin"\|"editor"\|"viewer"}` | 200 updated `Member` | 403 (§2 notes: cannot manage Owner/other Admin, cannot set `owner`, cannot change own role); 422 unknown role / `owner` |
| `PATCH /api/workspaces/{id}/members/{email}/cap` | user, Owner/Admin | `{"cap_minutes": 20.0 \| null}` (≥ 0; `null` clears the cap) | 200 updated `Member` | 403 role; 422 negative |
| `PATCH /api/workspaces/{id}/members/{email}/posting` | user, Owner/Admin | `{"can_post_social": true \| false}` | 200 updated `Member` | 403 role |
| `DELETE /api/workspaces/{id}/members/{email}` | user, Owner/Admin | — | 200 `{"detail": "Member removed."}` | 403 (§2: cannot remove Owner, cannot remove another Admin as Admin, cannot remove self — use leave); 404 not a member; 409 `CANNOT_REMOVE_OWNER` |

`Member` shape: `{"email", "role", "can_post_social", "cap_minutes",
"cap_used": float, "cap_remaining": float | null, "status",
"joined_at"}`. `cap_used` / `cap_remaining` are computed for the
current billing-anchored week (§4.3) and are `0` / `cap_minutes`
when no cap is set (`cap_remaining: null`). The list never returns
another member's full email to a Viewer — no: member emails ARE
shown to all members (a team needs to know who is in the room).
Masking (as in `referrals.mask_email`) does NOT apply inside a
workspace. What never leaves the server: invite token hashes,
share-link token hashes, and any social-account token.

### 3.3 Invites

| Method + path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `POST /api/workspaces/{id}/invites` | user, Owner/Admin | `{"email": "...", "role": "admin"\|"editor"\|"viewer", "can_post_social": false}` | 201 `{"invite": InvitePublic, "email_sent": bool, "smtp_configured": bool}` — `InvitePublic` has no token | 403 role; 422 bad email / bad role / `owner` role; 422 `PERSONAL_WORKSPACE` (Free/personal cannot invite); 409 `INVITE_ALREADY_PENDING`; 409 `ALREADY_MEMBER`; 409 `SEAT_LIMIT` is NOT raised here (seats are taken at accept, §1.3) — but the response includes `seats_remaining` so the UI can warn when the next accept would fail |
| `GET /api/workspaces/{id}/invites` | user, Owner/Admin | `?status=pending\|accepted\|revoked\|expired` (default pending) | `{"invites": [InvitePublic...]}` newest first | 403 role |
| `POST /api/workspaces/invites/accept` | user | `{"token": "..."}` — the raw token from the emailed link | 200 `{"workspace": WorkspaceSummary, "role": "..."}` | 404 unknown token; 410 `INVITE_EXPIRED`; 409 `INVITE_ALREADY_USED` (accepted or revoked); 409 `SEAT_LIMIT` (workspace full — "This workspace is full. Ask the owner to remove a member or upgrade."); 409 `ALREADY_MEMBER`; 422 `EMAIL_MISMATCH` (see §6.3) |
| `POST /api/workspaces/{id}/invites/{invite_id}/revoke` | user, Owner/Admin | — | 200 `{"detail": "Invite revoked."}` | 403 role; 404 unknown invite; 409 already accepted/revoked/expired |
| `POST /api/workspaces/{id}/invites/{invite_id}/resend` | user, Owner/Admin | — | 200 `{"invite": InvitePublic, "email_sent": bool}` — pending: same token, same expiry; accepted/expired: fresh token, fresh expiry, status back to pending (§1.4, §6.5) | 403 role; 404 unknown; 409 revoked; 429 resend rate limit (§6.5) |

`InvitePublic`: `{"id", "workspace_id", "workspace_name", "email",
"role", "can_post_social", "status", "invited_by", "created_at",
"expires_at", "accepted_at"}`. No token, no token hash, ever.

### 3.4 Minutes pool, caps, top-ups (workspace)

| Method + path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/usage?workspace_id={id}` | user, any member | — | 200 workspace usage shape (§4.5). Without the param, the existing personal shape is returned unchanged (§4.5). | 404 non-member; 403 Viewer (billing is Owner/Admin only — Viewers and Editors get 403 on the workspace usage endpoint) |
| `GET /api/workspaces/{id}/usage` | user, Owner/Admin | — | Same workspace usage shape as above (the canonical route; the `?workspace_id=` form exists so the dashboard usage card needs no new fetch) | 403 Editor/Viewer |
| `POST /api/workspaces/{id}/topup` | user, Owner/Admin | `{"pack_id": "..."}` — a top-up pack from the existing `topup_packs` store (`topups.py` / `topup_packs.py`); amount resolved server-side from the pack, never from the body | 201 order, same shape as the existing single-user top-up order flow (`razorpay_billing.create_topup`); minutes land in the workspace bucket only after verified payment (§4.4) | 403 role; 422 unknown pack / top-ups not allowed on the owner's plan (Free cannot buy top-ups — same `TOPUP_NOT_ALLOWED_MSG` rule as `topups.py`); 402/422 from the payment flow as today |
| `GET /api/workspaces/{id}/topups` | user, Owner/Admin | — | `{"buckets": [...], "topup_minutes": float}` — workspace buckets only (§4.4) | 403 role |

Top-up purchase reuses the existing Razorpay flow end to end; the
only workspace change is the bucket owner key (§4.4). No new payment
code paths, no client-sent amounts — the server-only payment
hardening (amount resolved server-side, activation only from a
verified webhook or server-side status check, idempotency) applies
unchanged.

### 3.5 Share links

| Method + path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `POST /api/workspaces/{id}/projects/{project_id}/share-links` | user, Owner/Admin | `{"expires_in_days": 7}` (1–30, default 7) | 201 `{"share_link": ShareLinkPublic, "url": "{APP_URL}/share/{raw_token}"}` — the ONLY response that ever carries a raw token, returned once at creation to the creator | 403 role; 404 project not in this workspace; 422 expiry out of range |
| `GET /api/workspaces/{id}/projects/{project_id}/share-links` | user, any member | — | `{"share_links": [ShareLinkPublic...]}` (no tokens) | 404 non-member / project not in workspace |
| `POST /api/workspaces/{id}/share-links/{link_id}/revoke` | user, Owner/Admin | — | 200 `{"detail": "Share link revoked."}` — also revokes every signed media URL minted for that project (§7) | 403 role; 404 unknown link; 409 already revoked/expired |
| `GET /api/share/{token}` | **none (public)** | — | 200 public project view (§7): project name, clip list with signed media URLs (60-min TTL), nothing else | 404 unknown / expired / revoked token (all three answer the same 404 — never say which) |

`ShareLinkPublic`: `{"id", "workspace_id", "project_id",
"project_name", "created_by", "created_at", "expires_at",
"revoked_at", "view_count", "last_viewed_at"}`.

### 3.6 Admin (platform admin)

All admin routes use `require_admin()` (cookie session) and are
audited (§9). They sit in `main.py` beside the existing
`/api/admin/users*` routes.

| Method + path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/admin/workspaces` | admin | `?limit=50&offset=0&search=&status=active\|revoked\|deleted` (same pagination shape as `GET /api/admin/users`) | `{"workspaces": [{id, name, kind, owner_email, status, seats_used, seat_limit, member_count, project_count, created_at}], "total": int}` | 401 not admin |
| `GET /api/admin/workspaces/{id}` | admin | — | Full `Workspace` + members + invites (public shape) + project count + usage summary | 404 unknown |
| `POST /api/admin/workspaces/{id}/revoke` | admin | `{"reason": "..."}` (required — an override without a reason is 422, same rule as `usage_limits.set_overrides`) | 200 `Workspace` with `status: "revoked"` | 404 unknown; 409 already revoked/deleted |
| `POST /api/admin/workspaces/{id}/restore` | admin | `{"reason": "..."}` (required) | 200 `Workspace` with `status: "active"` | 404 unknown; 409 not revoked |
| `PATCH /api/admin/workspaces/{id}/seats` | admin | `{"seat_limit_override": 10 \| null}` (`null` clears the override) | 200 `Workspace` | 404 unknown; 422 negative / zero |
| `GET /api/admin/workspaces/{id}/audit` | admin | `?limit=100` | Workspace events from `workspaces_audit.log`, newest first (§9) | 404 unknown |
| `POST /api/admin/workspaces/migrate` | admin | — | Migration summary (§8.2) | 409 already migrated (returns the stored summary instead — migration is idempotent, so this is a 200 with `already_migrated: true`, not an error; see §8.2) |
| `POST /api/admin/workspaces/rollback` | admin | `{"confirm": true}` required | Rollback summary (§8.3) | 422 missing confirm; 409 blockers (workspaces that cannot be rolled back, listed) |
| `GET /api/admin/workspaces/migration` | admin | — | The stored `workspace_migration.json` summary, or `{"migrated": false}` | — |

### 3.7 Bundled summary (the one-call page load)

`GET /api/workspaces/{id}/summary` returns one object so the
workspace page loads in a single call:

```json
{
  "workspace": {"id": "...", "name": "...", "kind": "team",
    "owner_email": "...", "status": "active",
    "seat_limit": 5, "seats_used": 3, "my_role": "admin",
    "my_cap_minutes": null, "my_can_post_social": true},
  "members": [{"email": "...", "role": "...", "can_post_social": true,
    "cap_minutes": null, "cap_used": 0, "cap_remaining": null, "status": "active"}],
  "usage": {"weekly": {"used": 42.5, "limit": 350, "resets_at": "..."},
    "topup_minutes": 60, "buckets": [],
    "storage": {"used_bytes": 123, "limit_bytes": 53687091200}},
  "pending_invites": 1
}
```

The `usage` block is included only for Owner/Admin (Editors and
Viewers get `"usage": null` — they are not billed and must not see
the pool numbers; the project pages show them only what they need:
whether an analyze is allowed, via the analyze endpoint's own
422). The frontend workspace page fetches exactly this plus
`GET /api/projects?workspace_id={id}` — two calls, not a fan-out.

### 3.8 Rate-limit rule for the new routes (read first, then build)

The 2026-11-25 screenshot sweep found the real defect: **one
`/dashboard` load fires 32 backend API calls** (double-fire,
`/api/usage` 7×) against the `general` rule (Free 60/min, Creator
120, Studio Pro 300, Business 1000 — `rate_limits.py`, `general`
rule with `per_plan`). Two quick loads 429 the second. The spec
therefore REQUIRES, as a build acceptance criterion:

1. The workspace page load makes at most **2** API calls
   (`summary` + project list, §3.7). No per-member usage calls, no
   per-project usage calls, no duplicate `summary` calls (React
   StrictMode double-effect must be guarded the way the upload-job
   poll was — fetch once, cache in state).
2. All new workspace routes fall under the existing `general` rule
   (`_rule_for()` in `rate_limits.py` returns `"general"` for any
   `/api/` path without a specific rule). **No new rate-limit rule
   is created.** The caller's own plan sets the `general` limit, as
   today — a Free member calling workspace endpoints gets the Free
   60/min. Workspace membership does not upgrade anyone's rate
   limit.
3. Invite accept (`POST /api/workspaces/invites/accept`) and share
   view (`GET /api/share/{token}`) are public-ish entry points:
   accept is keyed by the existing `general` rule; the share view
   is keyed per IP under `general` as well (it is a `GET /api/`
   path). No new rule, no exemption — an exemption would let a
   shared link be hammered for free.
4. The test suite must assert the call count: load the workspace
   page in the browser check and count `/api/` requests; fail the
   suite if it exceeds 4 (2 required + 2 headroom for the auth
   refresh retry in `authenticatedFetch`).

---

## 4. Minutes-pool rules

### 4.1 How the shared pool is computed

The pool is the OWNER's weekly allowance, nothing else:

```
pool_limit = effective_weekly_limit(owner_email)
    # usage_limits.effective_weekly_limit: plan weekly_minutes (or the
    # owner's per-user override from user_limit_overrides.json),
    # with the week's snapshot rule — a downgrade mid-week does not
    # cut the week's allowance; the limit in effect is the highest
    # the owner has had that week.
pool_week  = billing_week_window(owner_email, get_timezone(owner_email))
    # 7 days from the OWNER's subscription period_start, in the
    # OWNER's timezone (usage_limits.billing_week_window). Members'
    # own billing dates and timezones are irrelevant to the pool.
pool_used  = sum of ledger charge + reserve - release rows for this
             workspace inside pool_week (§4.2)
```

Consequences, stated plainly so nobody re-litigates them at build
time:

- Members do NOT bring their own weekly minutes into a workspace.
  A Studio Pro member inside a Free owner's workspace works from
  the Free pool (20/week). A Free member inside a Studio Pro owner's
  workspace works from the Studio Pro pool (350/week). The pool
  belongs to the room, and the room's plan is the owner's plan.
- When the owner upgrades, the pool rises right away (snapshot rule:
  `max(snapshot, current)`). When the owner downgrades, the pool
  stays at the week's highest limit until the next reset — exactly
  the existing `effective_weekly_limit()` behaviour, now keyed by
  workspace instead of by user.
- When ownership transfers, the pool, the week anchor and the
  timezone all move to the new owner on the next call — nothing is
  migrated, because nothing about the pool is stored; it is computed
  from the (new) owner every time. Ledger rows already written keep
  their `workspace_id` and count against the workspace regardless of
  who owns it now.
- A workspace whose owner is on Business (`weekly_minutes: None`)
  has an unlimited pool (`limit: null` in the usage response). Caps
  still apply (§4.3) — an Admin can cap a member even on an
  unlimited pool.
- The owner's per-user override (`PUT /api/admin/users/{email}/overrides`,
  `weekly_minutes`) changes the pool, because
  `effective_weekly_limit(owner_email)` reads it. That is intended:
  the admin override for the owner IS the pool override. There is no
  separate per-workspace weekly-limit override in v1; the seat
  override (§1.6) is the only per-workspace admin override.

### 4.2 Ledger hooks (workspace tagging)

`usage_limits.py` is extended, not replaced. Every ledger row gains
two optional fields (existing rows without them keep working — see
§4.6):

```json
{"id": "ulr_...", "user_id": "member@example.com",
 "workspace_id": "ws_9f2c41a0b7e3",
 "member_email": "member@example.com",
 "project_id": "...", "job_id": "...", "minutes": 12.5,
 "kind": "reserve", "created_at": "...", "ref": null,
 "bucket_allocations": [...]}
```

- `user_id` keeps its current meaning (the member who ran the job)
  so `usage_report()` and per-user accounting keep working.
- `workspace_id` is `null` for personal / pre-workspace work.
- `member_email` duplicates `user_id` on workspace rows so the
  per-member cap accounting (§4.3) never has to guess which field to
  read. (On personal rows it is also set, equal to `user_id`, so the
  two code paths are identical.)

New / changed functions in `usage_limits.py`:

- `check_and_reserve(email, project_id, minutes, now=None,
  workspace_id=None)` — the existing signature gains one optional
  keyword. When `workspace_id` is given, the check runs against the
  workspace pool (§4.1) and the member cap (§4.3) instead of the
  caller's personal pool. The reserve row carries both new fields.
  The whole check-then-reserve stays under the single `_LOCK`
  hold — the concurrency guarantee from the current docstring ("two
  jobs starting at once cannot overspend the same limit") now covers
  two members of the same workspace reserving at the same instant.
- `check_and_reserve_for_analyze(email, project, now=None,
  workspace_id=None)` — same optional keyword, passed through from
  the analyze endpoint, which reads the project's `workspace_id`.
  The video-length gate (`VIDEO_TOO_LONG`) and the storage gate
  (`STORAGE_FULL`) resolve their plan from the OWNER when a
  workspace is given (§5.2), from the caller otherwise.
- `charge_reserve(reserve_id, actual_minutes)` and
  `release_reserve(reserve_id)` — unchanged in signature; they
  already copy the reserve row's fields onto the charge/release
  rows, so the workspace tagging propagates automatically. Verify
  this by test, don't assume it: the charge rows written inside
  `charge_reserve` must carry `workspace_id` and `member_email`
  copied from the reserve row (today they copy `user_id`,
  `project_id`, `job_id` — the two new fields must be added to that
  copy list).
- `_used_in_window(email, start, end, workspace_id=None)` — gains
  the filter. With a workspace id it sums only rows whose
  `workspace_id` matches AND whose `created_at` is inside the
  window; without one it behaves exactly as today.
- `_used_in_window_for_member(workspace_id, member_email, start,
  end)` — new helper for cap accounting: same sum, filtered to one
  member inside one workspace.
- `get_usage(email, now=None, workspace_id=None)` — gains the
  optional keyword. With a workspace id it returns the §4.5
  workspace shape, computed from the owner. Without one it returns
  the current personal shape, byte-for-byte.

`settle_job(job_id, success, actual_minutes)` is unchanged — it
finds the reserve by `job_id`, and the reserve already carries the
workspace tagging.

### 4.3 Per-member caps

Rule order (fixed, test it): **cap check BEFORE pool check.**

1. The endpoint resolves the member row for the caller in this
   workspace. If `cap_minutes` is not `None`:
   `cap_used = _used_in_window_for_member(workspace_id, email,
   week_start, week_end)`; if `cap_used + minutes > cap_minutes`
   (with the same `1e-9` epsilon `check_and_reserve` uses), raise
   `LimitError("MEMBER_CAP_LIMIT", "You have used X of your Y
   minutes for this week in this workspace. Your weekly allowance
   renews on {reset date}. Ask a workspace admin to raise your
   allowance.", resets_at=week_end, action=None, status=422)`.
   The message names the member's own cap, never the pool.
2. Only then the pool check (§4.1): if the pool cannot cover the
   remainder, the existing `WEEKLY_LIMIT` / `VIDEO_EXCEEDS_WEEKLY_LIMIT`
   errors are raised, with the workspace pool numbers in them.

Cap accounting facts:

- A cap is **weekly, per billing-anchored week of the OWNER** — the
  same window as the pool. A member's cap does not reset on the
  member's own billing date.
- Cap usage counts charge + reserve − release, exactly like pool
  usage (§`_used_in_window`). A failed job releases its reserve, so
  it does not count against the cap — same as the pool.
- A cap of `0` is valid: the member can view but cannot run any job
  that charges minutes. (Analyzing an already-transcribed project
  charges nothing — `check_and_reserve_for_analyze` returns `None`
  — so a capped-at-0 member can still re-analyse; that is intended,
  it costs the workspace nothing.)
- Changing a cap mid-week applies immediately (no snapshot rule for
  caps — the snapshot rule exists to protect a downgrade from
  cutting a week's allowance, and a cap is an admin's deliberate
  per-person control, not a plan change). Lowering a cap below what
  the member already used this week blocks their next job with
  `MEMBER_CAP_LIMIT`; it never retroactively fails running jobs.
- Removing a member does NOT refund their used minutes. The pool
  keeps what they spent — the work was done.
- The owner's own cap, when set, is enforced on the owner exactly
  like any member's.
- `MEMBER_CAP_LIMIT` is a new `LimitError` code. It must appear in
  the same error shape as the existing ones (`detail: {code,
  message, resets_at, action}`) so `lib/limits.ts` renders it
  without a frontend change.

### 4.4 Top-up buckets: per-workspace (decided)

**Decision: top-up buckets for workspace work are per-workspace,
not per-user.** Justification:

- The pool is shared, so the extra-minutes pool must be shared too.
  If top-ups stayed per-user, a member's personal top-up minutes
  would silently pay for team work, the workspace usage page could
  not show a single honest "extra minutes" number, and removing a
  member would strand or steal minutes depending on whose bucket
  paid.
- Referral / promo / admin-grant buckets are personal rewards.
  Spending a personal reward on team work would let one member
  donate personal value to the team without anyone agreeing to it,
  and the referral audit (`referral_reward_paid`) would no longer
  reconcile. So personal buckets are NOT spendable inside a
  workspace at all: inside a workspace, the only extra minutes are
  workspace buckets.
- The buyer is the workspace (Owner/Admin), the payer is the owner's
  payment flow, and the minutes belong to the room. When the owner
  changes, the buckets stay with the room.

Implementation (in `topups.py`, the single source of truth for
extra minutes since Task 3):

- Bucket rows gain an owner key that is today the user email.
  Workspace buckets use the key `"ws:{workspace_id}"` as the bucket
  owner. `create_bucket()`, `deduct()`, `refund_to_buckets()`,
  `total_extra_minutes()` and `list_buckets()` take the owner key
  as they do today — the key is an opaque string, so no signature
  change is needed beyond accepting the `ws:` prefix and refusing
  to mix prefixes (a `ws:` key never matches a user email, and a
  user email never starts with `ws:` — validate that at the top of
  `create_bucket`).
- `usage_limits.check_and_reserve(..., workspace_id=...)` draws the
  shortfall from the workspace buckets (earliest-expiry-first,
  exactly as `_deduct_topup_locked` does today) and records
  `bucket_allocations` on the reserve row, so a release refunds to
  the SAME workspace buckets. The `topup_use` informational row is
  written with the same `workspace_id`.
- A workspace bucket's `source` is `"topup"` (bought) or
  `"admin_grant"` (platform admin grant). Referral/promo buckets are
  never created with a `ws:` owner — `create_bucket` refuses
  `source in ("referral", "promo")` with a `ws:` owner (422).
- Expiry is unchanged: a bucket expires exactly `validity_days`
  after grant/purchase; the clock never restarts on first use
  (`topups.py` header). Workspace top-up packs use the same
  `topup_packs` store and the same validity as personal packs.
- `grant_topup()` (admin/test helper in `usage_limits.py`) gains a
  `workspace_id` keyword that grants into the workspace bucket
  instead of the user's.
- The admin grant/revoke endpoints
  (`POST /api/admin/users/{id}/grant-minutes`, `/revoke-minutes`)
  stay per-user. Workspace grants go through a new admin route in
  the workspace admin set — **OPEN** (§11.3): this spec does not add
  the route; the build adds `POST
  /api/admin/workspaces/{id}/grant-minutes` mirroring the user one,
  or the admin uses the workspace top-up purchase flow. Flagged so
  it is not forgotten.

### 4.5 What `GET /api/usage` returns for a workspace member

`GET /api/usage?workspace_id={id}` (Owner/Admin only — Editors and
Viewers get 403, §2):

```json
{
  "workspace_id": "ws_9f2c41a0b7e3",
  "workspace_name": "Acme Films",
  "timezone": "Asia/Kolkata",
  "weekly": {"used": 42.5, "limit": 350, "resets_at": "2026-12-03T00:00:00+05:30"},
  "topup_minutes": 60,
  "extra_minutes": 60,
  "buckets": [{"id": "...", "source": "topup", "minutes_total": 60,
    "minutes_remaining": 60, "expires_at": "..."}],
  "storage": {"used_bytes": 123456, "limit_bytes": 53687091200},
  "members": [
    {"email": "owner@example.com", "role": "owner", "used": 30.0,
     "cap_minutes": null, "cap_remaining": null},
    {"email": "editor@example.com", "role": "editor", "used": 12.5,
     "cap_minutes": 20.0, "cap_remaining": 7.5}
  ]
}
```

- `timezone` is the OWNER's timezone (the pool's week is anchored
  in it). `resets_at` is the pool week end in ISO form, as today.
- `weekly.used` is the workspace total for the current pool week;
  `members[].used` is each member's slice of it (the two must sum
  to `weekly.used` — assert this in tests).
- `storage.limit_bytes` is the OWNER's plan `storage_gb` in bytes;
  `storage.used_bytes` is the live sum over the workspace's
  projects (§5.3). Storage is computed live from disk, never a
  cached counter — the same rule as `get_usage()` today.
- `buckets` are workspace buckets only (§4.4). Personal buckets are
  not listed here and not spendable here.
- Without `?workspace_id=`, `GET /api/usage` returns exactly the
  current personal shape (`timezone`, `weekly`, `topup_minutes`,
  `extra_minutes`, `buckets`, `storage`) — byte-for-byte, no new
  fields, no changed field names. The personal shape is the
  caller's PERSONAL workspace (their own pool), which after §8 is
  the same numbers as before migration, because the personal
  workspace's owner is the caller.

### 4.6 Legacy rows (no workspace_id)

Ledger rows written before Phase 7 have no `workspace_id`. They are
treated as personal rows of their `user_id`: `_used_in_window`
without a workspace filter counts them exactly as today, and
`get_usage(email)` (no workspace) counts them. A legacy row is
never retroactively assigned to a workspace by a migration — §8
moves projects, not ledger rows. The per-member cap helper ignores
rows with `workspace_id: null` when a workspace is given. This is
what "existing single-user data still works unchanged" means for
minutes: the numbers a user sees on `GET /api/usage` the day after
the deploy are the numbers they saw the day before.

---

## 5. Project scoping rules

### 5.1 The new field

`projects.py` `create_project()` gains `workspace_id: str | None =
None`. The stored project record gains:

```json
{"id": "...", "name": "...", "plan_slug": "studio-pro",
 "user_email": "editor@example.com",
 "workspace_id": "ws_9f2c41a0b7e3", "...existing fields..."}
```

- `user_email` keeps its current meaning: the member who created
  the project. It is the creator, not the owner — the workspace
  owns the project, the creator is recorded for audit.
- `workspace_id: null` means personal / legacy (pre-Phase-7, or the
  seeded `demo` project, which stays ownerless and `workspace_id:
  null` — see §5.5).
- `plan_slug` on a workspace project is the OWNER's effective plan
  slug at creation time, resolved server-side
  (`_effective_plan(owner_email).slug`), never from the request
  body. The existing rule ("the plan recorded on the project comes
  from the user's subscription, never from the body's plan_slug")
  now reads "from the workspace owner's subscription" for workspace
  projects. `set_retention()` validates against the OWNER's plan
  `retention_options` for the same reason.

### 5.2 How the existing per-user routes behave

Every project route that today calls `_check_clip_owner(project,
user_email)` switches to a new shared gate
`_check_project_access(project, user_email, min_role)` in `main.py`:

- Project with `workspace_id: null` → the old rule, unchanged:
  owner (or ownerless legacy/demo) only.
- Project with a `workspace_id` → the caller must be an active
  member of that workspace with at least `min_role` (§2). A
  non-member gets 404; a member with too low a role gets 403.
- `min_role` per route: read routes (`GET /api/projects/{id}`,
  `GET .../analysis`, `GET .../clips`, downloads) need `viewer`;
  edit routes (rename, retention, highlights, clip-duration) need
  `editor`; analyze/render/combine/trim need `editor`; delete
  needs `admin`; publish needs `editor` + `can_post_social` (§2).

Routes, concretely:

| Route | Workspace behaviour |
|---|---|
| `POST /api/projects` | Body gains optional `workspace_id`. Without it, the project lands in the caller's personal workspace (`workspace_id` = personal id after migration, `null` before it — §8). With it, the caller must be Editor+ in that workspace; the project is created with the owner's plan slug and the owner's retention defaults. 404 unknown workspace / not a member; 403 Viewer creating. |
| `POST /api/upload` (multipart) | Form gains optional `workspace_id`. Without it, the video lands in the caller's personal workspace. With it, the caller must be Editor+ in that workspace (404 unknown workspace / not a member; 403 Viewer); the project is created with the owner's plan slug and the upload is checked against the workspace storage quota before any byte lands (`accept_upload` uses `compute_workspace_usage`, the owner's plan limit). **UI (built 2026-11-26):** the dashboard upload form targets the active workspace — the one the sidebar switcher shows, remembered in localStorage (`shortsage-active-workspace`) — and says plainly where the video will land (personal by default; the team workspace name when one is active). A Viewer on the active team workspace cannot upload at all: the form explains it and disables the button (the server would refuse with 403 anyway). The workspace page has an "Upload a video to this workspace" entry (Editor+ only, no new API call) that sets the active workspace and opens the dashboard uploader. The form never enforces workspace limits client-side — it cannot know the owner's pool (Editors cannot even read it), so the personal-usage pre-checks are skipped for workspace uploads and the server answers honestly. Suite: `backend/tests/test_workspace_upload.py` (22 checks). |
| `GET /api/projects` | Gains optional `?workspace_id=`. With it: only that workspace's projects, newest first, caller must be a member (404 otherwise). Without it: the caller's PERSONAL workspace projects only (plus ownerless legacy/demo, as today). It deliberately does NOT return every workspace's projects at once — the dashboard workspace page passes the id explicitly, and a combined list would leak team project names into the personal view. |
| `GET /api/projects/{id}`, `PATCH ...` (rename), `PATCH .../retention`, `DELETE ...` | Via `_check_project_access` with the roles above. Delete also deletes stored files, as today (`storage_usage.delete_project_files`). |
| `POST .../analyze`, `POST .../render`, `POST .../combine`, clip routes (`/clips/...`, `/clips/{id}/render`, `/trim`, `/clean`, `/publish`, `/schedule`) | Via `_check_project_access` (Editor+). The analyze reserve is workspace-scoped (§4.2) — the endpoint passes `project["workspace_id"]` into `check_and_reserve_for_analyze`. Render / safety checks (`check_render_safety`) resolve safety limits from the OWNER's plan + per-user overrides for the OWNER, except the per-member daily caps (§4.1 note: render-seconds and clips-per-day are counted per MEMBER — see §5.6). |
| `GET /api/projects/{id}/download`, `/download-all` | Viewer+ may download rendered clips and the source video. Source download for a share-link viewer is NOT allowed (§7). |
| `GET /api/projects/{id}/analysis` | Viewer+ may read. |

### 5.3 Storage

Storage accounting (`storage_usage.compute_usage(email, plan)`) is
per-user today. For a workspace:

- `used_bytes` = live sum of stored files for all projects whose
  `workspace_id` is this workspace (source videos + clips +
  combined outputs + brand-kit files under the workspace brand-kit
  directory, §1.7). Computed live from disk, never cached.
- `limit_bytes` = OWNER's plan `storage_gb` × 1024³.
- The `STORAGE_FULL` block in `check_and_reserve_for_analyze`
  uses the workspace usage + owner plan when the project is in a
  workspace. The existing message ("Storage full: you are using X
  of Y on the {plan} plan...") is reused with the workspace numbers.
- Deleting a workspace project frees its files immediately and the
  workspace usage drops on the next read — the same "delete frees
  immediately" rule as the personal storage spec.
- The retention sweeper (`storage_sweep.py`) deletes expired
  projects by `expires_at` regardless of workspace; it needs no
  workspace awareness beyond not crashing on the new field.
- **OPEN** (§11.6): the per-user storage overview in the admin
  (`GET /api/admin/storage/overview`) counts by `user_email`. A
  workspace project counts toward its creator today. Whether the
  admin storage page should gain a per-workspace view is undecided
  — the build must not silently double-count workspace files under
  both the creator and the owner.

### 5.4 Leaving and deleting

- **A member leaves / is removed:** nothing moves. Projects stay in
  the workspace with their creator recorded. Jobs the member started
  keep running under their reserve (the reserve is settled by
  `settle_job` on completion, as today) — removing a member does
  not cancel in-flight jobs. The member's future access is gone
  immediately; their ledger rows stay for accounting.
- **The Owner leaves:** blocked (409 `OWNER_MUST_TRANSFER`, §3.1).
  Ownership must transfer first. The transfer moves the pool, the
  week anchor, the storage limit and the plan gates to the new owner
  (§4.1) — projects, members, caps, invites and share links are
  untouched.
- **The Owner deletes the workspace:** every project in it is
  deleted the same way `DELETE /api/projects/{id}` deletes one
  (record + stored source video + generated clips + analysis +
  combined outputs), then the workspace row becomes a `deleted`
  tombstone, members/invites/share links are removed, and workspace
  buckets are voided (unspent workspace top-up minutes are gone —
  the delete confirmation copy must say this plainly: "Any unused
  extra minutes in this workspace will be lost."). The personal
  workspace can never be deleted (409).
- **A platform admin revokes the workspace (§9):** nothing is
  deleted. Projects are frozen: reads 403 for members, no new jobs,
  running jobs are left to settle (they were already reserved). A
  restore returns everything exactly as it was. Revoke is the
  reversible action; delete is the destructive one.

### 5.5 Legacy and demo projects

- Projects with `user_email` set and `workspace_id: null` behave
  exactly as today until §8 migration assigns them to their owner's
  personal workspace.
- The seeded `demo` project (`projects.py`: `create_project("demo",
  "Demo project — my first long video", "creator")`, no owner) stays
  ownerless with `workspace_id: null` and stays visible to everyone,
  as today. The migration MUST NOT assign it to anyone's personal
  workspace (it has no owner to assign it to). The migration test
  asserts this.
- `_check_clip_owner` stays in `main.py` for the ownerless path and
  is called by `_check_project_access` when `workspace_id` is null
  — the old function is not deleted, it is wrapped.

### 5.6 Brand kit + social accounts sharing rules

**Brand kit** (store: `brandkit.json`, §1.7):

- A workspace has ONE brand kit, shared by all members. Viewers
  see it read-only on the project/render pages (the watermark/logo
  that will be applied); Editors see it too but cannot change it.
- Only Owner/Admin may add/remove logos, fonts, templates or
  intro/outro. The plan caps (`brandkit_max_logos` etc.) resolve
  from the OWNER's plan — an Editor on a Free personal plan inside
  a Studio Pro owner's workspace gets the Studio Pro caps, because
  the caps belong to the room.
- A render of a workspace project applies the WORKSPACE brand kit,
  never the acting member's personal brand kit. A render of a
  personal project applies the personal kit, as today.
- When a workspace is deleted, its brand-kit files under
  `backend/data/brandkit/ws_<hash>/` are deleted with it. When a
  member leaves, nothing about the brand kit changes.

**Social accounts** (store: `connections.py`, §1.7):

- A workspace has its own connections, shared by all members.
  Connecting one is Owner/Admin only. Disconnecting one is
  Owner/Admin only. The connection record carries `shared_by` so
  the audit shows who connected it.
- Publishing a workspace project's clip uses a WORKSPACE connection
  only — never the acting member's personal connection. (A member's
  personal YouTube account must not receive a team's clip because
  that member happened to press Publish.) The publish form for a
  workspace project lists workspace connections only.
- Publishing still needs the per-member permission: the acting
  member must have `can_post_social: true` AND role Editor or above
  (§2). The publish job records both the acting member and the
  workspace connection used.
- The existing per-user publishing is unchanged for personal
  projects: the signed-in user's own connection, with the owner's
  connection as the admin fallback (`main.py` `_signed_in_email`
  logic). Workspace publishing adds a third case, it does not
  replace the first two.
- Publish quotas/budgets (`publish_settings.py`: daily budgets per
  platform, per-user upload caps) apply per WORKSPACE for workspace
  publishes, keyed by `workspace_id`, not by the acting member.
  Personal publishes keep the per-user keying. The build must add
  the workspace key — **DECIDED + BUILT 2026-11-26 (§11.5
  resolved):** the budget numbers are the OWNER's plan values
  (the §11.5(b) default): a workspace clip is checked against the
  workspace's own quota use first, with the app-wide Google quota
  as the backstop for YouTube, and the central daily budget counts
  the workspace's own posts (`posts_today_for_workspace`,
  `quota_used_today(..., workspace_id=...)`, `uploads_today_for_workspace`),
  so one member cannot spend another member's budget. The publish
  form's plan gates (`GET /api/clips/{id}/publish-jobs`) resolve
  from the OWNER's plan for workspace clips, not the acting
  member's own plan.

---

## 6. Invite flow

### 6.1 Token generation

- Raw token: `secrets.token_urlsafe(32)` (256 bits, URL-safe).
  Never a sequential id, never derived from the email or workspace
  id.
- Stored: `hashlib.sha256(raw.encode()).hexdigest()` in
  `token_hash`. The raw token is never stored, never logged, never
  returned by any HTTP response except the creation response's
  `url` field (§3.3) — and that URL is shown once, to the inviter
  who created it, so they can copy it if email fails. The accept
  endpoint hashes the presented token and compares with
  `hmac.compare_digest`.
- Single-use: the accept path flips `status` pending → accepted
  under the same `_LOCK` hold as the seat check and member insert.
  A second accept with the same token finds status `accepted` and
  answers 409 `INVITE_ALREADY_USED`.
- Expiry: `expires_at = created_at + 7 days`. No extension on
  resend (§1.4). Expired invites answer 410 on accept, and are
  listed with status `expired` after lazy expiry (§1.4).

### 6.2 Email content

Sent via `email.send_email(to, subject, text_body, html_body)`
(`backend/app/email.py:191`) — the same SMTP settings the
verification and reset emails use (env-first, admin-set secret
file). No new mail provider, no new credentials.

- Subject: `"You are invited to join {workspace_name} on ShortSage"`
- Body (plain language, no provider names, no emojis):
  > `{inviter_email} invited you to join the workspace
  > "{workspace_name}" on ShortSage as {role}.`
  >
  > `Use this link to accept. The link works once and expires on
  > {expiry date}.`
  >
  > `{APP_URL}/invite/accept?token={raw_token}`
  >
  > `If you do not have a ShortSage account yet, create one first
  > with this same email address, then use the link. If you were not
  > expecting this invite, ignore this email.`
- `APP_URL` is `os.getenv("APP_URL") or
  os.getenv("NEXT_PUBLIC_APP_URL") or "http://localhost:3000"` — the
  same resolution `referrals.py` uses.
- When SMTP is not configured (`email.smtp_configured()` false):
  invite creation still succeeds (201) with `email_sent: false`
  and `smtp_configured: false`, and the response carries the accept
  URL once so the inviter can share it by hand. The failure is
  honest and visible, never a silent 500 — the same rule as
  `send_verification()`, which logs and returns instead of raising.
  The invite email is never sent through any other channel.

### 6.3 Accept flow

1. The invitee opens `{APP_URL}/invite/accept?token=...`. The
   frontend page (`frontend/src/app/invite/accept/page.tsx`, new)
   shows the workspace name and role — fetched from a public
   lookup? No: there is NO public invite-preview endpoint (it would
   let anyone probe tokens). The page reads the token from the URL
   and, once the user is signed in, calls
   `POST /api/workspaces/invites/accept` with it. Before sign-in
   the page says only: "Sign in to accept your invite."
2. **Existing user, signed in:** accept runs the checks in order —
   token known (else 404), invite pending (else 410/409), email
   matches the invite (else 422 `EMAIL_MISMATCH` — the invite was
   sent to a different address; the user must sign in with the
   invited address, they cannot accept someone else's invite),
   not already a member (409 `ALREADY_MEMBER`), seat available
   (409 `SEAT_LIMIT`). Then, under one lock: member row inserted
   (role + `can_post_social` copied from the invite), invite
   flipped to `accepted` with `accepted_at`, audit event
   `invite_accepted`.
3. **Brand-new user:** they register first (the normal register
   flow, unchanged — including the device rule from `devices.py`:
   one account per device still applies to the new account).
   Registration does NOT auto-accept the invite. After registering
   they return to the same link (the token stays in the URL) and
   accept as in step 2. The accept endpoint must work for an
   account created seconds earlier — no caching of the member list
   that could miss them.
4. **Email verification:** if email verification is turned ON
   (`auth_methods.email_enabled()`), the invitee must have a
   verified email before accepting — reuse
   `referrals.is_email_verified()` / `referee_is_confirmed()`. An
   unverified invitee gets 422 `EMAIL_NOT_VERIFIED` with the plain
   message "Verify your email first, then accept the invite." When
   verification is OFF, every account counts as confirmed (the same
   rule as referrals). This reuses the existing verified set
   (`devices.json` `verified_emails`) — no new verification store.

### 6.4 Seat exhaustion and already-member

- Seat check at accept time only (§1.3): `seats_used (active
  members) >= seat_limit_for(workspace)` → 409 `SEAT_LIMIT`,
  message: "This workspace is full. Ask the owner to remove a
  member or upgrade the plan." The invite stays `pending` — the
  invitee can retry the same link after a seat frees up, until it
  expires. A failed accept never consumes the token.
- The check-then-insert is one locked section: two invitees
  accepting the last seat at the same instant cannot both get in
  (the same race `check_and_reserve` closes for minutes).
- Invite to an already-member email: create answers 409
  `ALREADY_MEMBER` ("That person is already a member of this
  workspace."). Accept by someone who became a member through
  another invite in the meantime answers the same 409.
- Invite to the owner's own email: 409 `ALREADY_MEMBER` (the owner
  is always a member).
- An invite created while seats are full is allowed (creation does
  not check seats) — it simply cannot be accepted until a seat
  frees. The create response includes `seats_remaining` so the UI
  can warn the inviter.

### 6.5 Resend, revoke, rate limits

- Resend (decided 2026-11-26, supersedes the earlier same-token-only
  rule): a pending, unexpired invite is re-sent with the same token,
  same expiry, `resent_count += 1`, `last_sent_at = now`. A resend of
  an accepted or expired invite mints a FRESH token (new
  `token_hash` / `token_enc`, status back to `pending`, fresh
  `expires_at` = now + 7 days, `accepted_at` cleared) and the old
  link stops working. A resend of a revoked invite is 409. At most 3
  resends per invite per 24 hours (counted from `last_sent_at` +
  `resent_count` — no new store); the 4th answers 429. The cap counts
  resends, not tokens, and is checked before any minting. This is an
  application rule, not a `rate_limits.py` rule — the endpoint checks
  it and returns 429 with `Retry-After: 86400`.
- Revoke: Owner/Admin only; flips status to `revoked` with
  `revoked_at` / `revoked_by`. A revoked token's accept answers 409
  `INVITE_ALREADY_USED` (never "revoked" — the distinction leaks
  nothing useful and keeps the accept error surface to 404 / 410 /
  409).
- Invites are listed only to Owner/Admin (§3.3). Editors and
  Viewers cannot see who was invited.

---

## 7. Share links

### 7.1 Token format and the public page

- Raw token: `secrets.token_urlsafe(32)`, stored as SHA-256 hex
  (§1.5). Public URL: `{APP_URL}/share/{raw_token}`.
- `GET /api/share/{token}` is public (no auth, no session). It
  hashes the token, looks it up, and answers 404 for unknown,
  expired or revoked links — all three identical, so a stranger
  cannot tell which.
- On success it returns the public view (and increments
  `view_count` / `last_viewed_at` under the store lock):
  `{"project": {"id", "name", "status", "duration_sec"},
  "clips": [{"id", "title", "duration_sec", "video_url",
  "srt_url"}]}`. The `video_url` / `srt_url` values are signed
  media URLs, not direct file paths (§7.2). No member list, no
  workspace name, no usage, no billing, no other projects, no
  analysis text, no transcript.
- The frontend public page (`frontend/src/app/share/[token]/page.tsx`,
  new, no auth required) renders the project name and the clip
  players from that response. It has no edit controls, no upload,
  no navigation into the dashboard.

### 7.2 Signed media URLs for private viewing

Reuse `signed_urls.py` exactly — do not build a second signing
scheme:

- For each rendered clip file, the share endpoint calls
  `signed_urls.mint(file_path, ttl_minutes=60)` and returns
  `build_url(base_url, file_path)` — the existing
  `/api/media/signed/{token}?exp=...&sig=...` shape, HMAC-SHA256
  over (token, path, expiry) with `SHORTSAGE_SIGNED_URL_SECRET`
  or the generated `.signed_url_key` file (0600). Default TTL 60
  minutes, the same as the publish flow.
- Signed URLs are minted per view (per `GET /api/share/{token}`
  call), not stored on the share-link record. A viewer who keeps
  the page open past the TTL gets a 404 on the media (the same as a
  revoked publish URL) and refreshes the share page for fresh URLs.
- Revoking a share link calls `signed_urls.revoke_for_path()` for
  every file of that project, so already-issued media URLs die
  immediately — the TTL is only a backstop, the same rule as the
  publish flow ("revoked the moment the job finishes").
- The source video is NEVER included in a share view. Viewers get
  rendered clips only. **OPEN** (§11.7): whether a source-video
  download should ever be offered on a share link — this spec says
  no in v1; the user may allow it later, and that change must be a
  deliberate spec change, not a quiet addition.

### 7.3 What a viewer can and cannot do

Can: open the link, see the project name and clip list, play
rendered clips, download rendered clips and their SRT files (the
signed URLs serve them).

Cannot: see any other project, see members or the workspace name,
see usage or billing, edit / rename / delete anything, analyze,
render, publish, schedule, comment, see the transcript or the
analysis, download the source video, or use the link after expiry
or revocation. There is no "request access" flow in v1 — a viewer
who wants in asks a member out of band.

Expiry is enforced on every `GET /api/share/{token}` (compare
`expires_at` with now; lazy-flip the stored status the way invites
do). A link that expired answers 404, exactly like a revoked one.

---

## 8. Migration + rollback

### 8.1 What migration does

One personal workspace per existing user:

- For every email in `subscriptions.json` (`subscriptions.list_subscriptions()`
  — the full user list, including users who only ever auto-provisioned
  Starter) AND every email that owns a project in `projects.PROJECTS`
  (a user could own projects without a subscription row in theory —
  cover both sources, dedupe by lower-cased email):
  1. Create a workspace: `kind: "personal"`, `name:
     "{local_part}'s personal workspace"` where `local_part` is the
     part before `@` (e.g. `madhukarreddy1237's personal workspace`),
     `owner_email: email`, `status: "active"`,
     `created_by_migration: true`.
  2. Insert the single member row: the owner, role `owner`,
     `can_post_social: false`, `cap_minutes: null`.
  3. Move their projects: every project with `user_email == email`
     gets `workspace_id = <personal workspace id>`. Projects are
     in-memory (`projects.PROJECTS`) — the migration sets the field
     on the live dicts AND the migration log records the count, so
     a restart after migration does not silently un-move them:
     **note the in-memory problem.** `projects.py` is in-memory and
     lost on restart (its own docstring). A migration that only
     touches the live dict evaporates on the next restart. So the
     migration ALSO writes a durable record:
     `workspace_migration.json` keeps
     `{"personal_workspace_by_email": {email: workspace_id}}`, and
     `projects.create_project()` / the project list path re-attaches
     a legacy project (`workspace_id: null`, `user_email` set) to
     its owner's personal workspace on first sight after a restart,
     using that map. This re-attach is the only auto-migration in
     the system, and it is idempotent by construction (a project
     that already has a `workspace_id` is never touched).
  4. The seeded `demo` project is NOT moved (no owner, §5.5).
- Ledger rows are NOT moved (§4.6). Top-up buckets are NOT moved
  (personal buckets stay personal; the personal workspace's pool is
  the owner's own pool, so the numbers reconcile without moving
  anything). Brand-kit files and social connections are NOT moved
  (they are already keyed by the owner's email, and the personal
  workspace reads the owner's personal records — a personal
  workspace has no separate brand kit or connections; §5.6 sharing
  applies to team workspaces only).

### 8.2 Running it (admin-triggered, idempotent)

- Endpoint: `POST /api/admin/workspaces/migrate` (admin session,
  §3.6). It is the ONLY trigger. There is no auto-migration on
  first request and no startup hook — the weekly-only migration
  (`ensure_weekly_only_migration()`) auto-runs, and this one
  deliberately does not, because creating a workspace per user is
  a visible, auditable act the platform admin should choose to run.
- Idempotency: the endpoint reads `workspace_migration.json`. If
  `migrated: true`, it returns 200 with the stored summary plus
  `already_migrated: true` and creates nothing. If a run is
  interrupted (crash mid-way), re-running it skips every email that
  already has a personal workspace (looked up in the store, not
  just in the log) and finishes the rest. The log records
  `workspaces_created`, `projects_moved`, `users_seen`,
  `demo_skipped: true`, `migrated_at`, and per-email failures (a
  failure for one user must not abort the rest — it is recorded and
  the run continues).
- The endpoint returns the summary; the admin page
  (`/handrika/workspaces`, new — §9) shows it. The migration also
  writes audit event `workspace_migrated` with the counts.
- After migration, a brand-new user who registers gets their
  personal workspace lazily: the first workspace read for an email
  with no personal workspace creates one on the spot
  (`get_or_create_personal_workspace(email)` in `workspaces.py`,
  called from `GET /api/workspaces` and from project creation).
  This is the same auto-provision pattern as
  `subscriptions.get_subscription()` auto-provisioning Starter —
  one function, one lock, idempotent. It does NOT run for
  logged-out visitors.

### 8.3 Rollback

Two layers, both named so they cannot be confused:

1. **Runtime flag — `SHORTSAGE_WORKSPACES_ENABLED`.** Env var,
   read at import like the other `SHORTSAGE_*` flags. `0` =
   workspaces off: every `/api/workspaces/*` route answers 503
   `{"detail": "Team workspaces are turned off."}`, the
   `?workspace_id=` parameter is ignored, and project routes
   behave exactly as before Phase 7 (per-user ownership via
   `_check_clip_owner`, personal pool via `get_usage(email)`).
   The flag is the emergency off-switch; it deletes nothing and
   changes no stored data. Default `1` (on). The flag must be
   checked in `main.py` at the route level, not inside
   `workspaces.py` — a disabled module must not be importable
   into the request path at all.
2. **Data rollback — `POST /api/admin/workspaces/rollback`**
   (admin session, `{"confirm": true}` required). What it does:
   - Sets `workspace_migration.json`: `{"migrated": false,
     "rollback": true, "rolled_back_at": ...}` — the stored flag
     is the field named **`rollback`** in that file, mirroring
     `weekly_only_migration.json`, which carries the same
     `rollback` field name for the same purpose.
   - For every workspace with `created_by_migration: true` AND
     exactly one active member (the owner) AND no pending invites
     AND no share links AND no team projects created after
     migration (i.e. it is still just the owner's own moved
     projects): set its projects' `workspace_id` back to `null`,
     delete the workspace row and its member row, and remove the
     email from `personal_workspace_by_email`.
   - Any migration-created workspace that fails those conditions
     (someone was invited, a share link exists, a second member
     joined) is a BLOCKER: the endpoint answers 409 listing every
     blocker (`{"detail": "...", "blockers": [{"workspace_id",
     "reason"}]}`) and rolls back NOTHING — partial rollback would
     strand a team. The admin resolves the blockers by hand (remove
     members / revoke links) and re-runs.
   - Team workspaces (`created_by_migration: false`) are NEVER
     touched by rollback. A rollback after teams exist only ever
     removes the untouched personal rooms.
   - Writes audit event `workspace_rollback` with the counts.

### 8.4 Verifying existing single-user data still works unchanged

Before the migration endpoint is called in production, and after
every rollback, the build must run this checklist against a copy
of the live data dir (never the live dir itself):

1. `GET /api/projects` for a user with only a personal workspace
   returns exactly the projects `GET /api/projects` returned
   before migration, in the same order, with the same fields plus
   only the new `workspace_id`.
2. `GET /api/usage` (no param) returns the same `weekly.used`,
   `weekly.limit`, `resets_at`, `topup_minutes` and `storage`
   numbers as before migration, to the minute and the byte.
3. `POST /api/projects/{id}/analyze` on an existing project still
   reserves from the owner's personal pool and settles on success
   / releases on failure (`settle_job` path unchanged).
4. The `demo` project is still ownerless, still listed, still
   `workspace_id: null`.
5. A user who never had a subscription row but owns projects still
   lists those projects (migration source covers project owners,
   §8.1).
6. With `SHORTSAGE_WORKSPACES_ENABLED=0`, every pre-Phase-7
   request behaves byte-identically to before (the flag test).

These six checks are also cases in `test_workspace_migration.py`
(§10), run against the isolated test server, not by hand.

---

## 9. Admin (platform admin)

Admin UI: new page `/handrika/workspaces` (list + detail + revoke /
restore + seat override + migration panel + audit). It reuses the
existing admin shell (cookie session, `credentials: 'include'`,
`adminMe()`), exactly like `/handrika/users` and `/handrika/plans`.

- **List** — `GET /api/admin/workspaces` (§3.6): id, name, kind,
  owner, status, seats used / limit, member count, project count,
  created date. Search by name or owner email; filter by status.
- **Detail** — `GET /api/admin/workspaces/{id}`: full workspace,
  members, pending invites (public shape), project count, usage
  summary (pool used / limit / resets), workspace buckets.
- **Revoke** — `POST /api/admin/workspaces/{id}/revoke`
  (`{"reason"}` required): status → `revoked`. Members lose access
  immediately (§2); projects freeze; nothing is deleted; the
  owner's billing is untouched (revoking a workspace is not banning
  a user — `user_bans.py` is a different system and is not touched
  by this). **Restore** reverses it. Both are audit-logged with the
  reason.
- **Seat override** — `PATCH /api/admin/workspaces/{id}/seats`
  (§3.6). Lowering an override below the current member count does
  NOT remove members — it blocks the next invite accept with
  `SEAT_LIMIT` until the count fits. That rule must be in the UI
  copy next to the field.
- **Migration panel** — shows `GET
  /api/admin/workspaces/migration`, with Run migration / Rollback
  buttons (both confirm-first, both audit-logged).

### 9.1 Audit events (every audited event name)

All workspace events go to `backend/data/workspaces_audit.log`
(JSON lines, shape `{"ts", "at", "event", "email", "detail",
"workspace_id"}` — the same shape as `admin_audit.log`, plus the
workspace id). `admin_audit.list_combined()` gains the source
`"workspaces"` (add it to the `SOURCES` tuple and read the new
file, mirroring the existing `devices` source). Audit writes never
raise and never contain secrets, tokens, token hashes, or social
account tokens — the same rule as `log_admin_event()`. The actor
`email` is the signed-in user for user actions, the admin session
email for admin actions, `"system"` for lazy expiry.

| Event | When | Detail (plain text, no secrets) |
|---|---|---|
| `workspace_created` | `POST /api/workspaces` | `Workspace {name} ({id}) created by {email}.` |
| `workspace_renamed` | `PATCH /api/workspaces/{id}` | `Workspace {id} renamed to "{name}" by {email}.` |
| `workspace_deleted` | `DELETE /api/workspaces/{id}` | `Workspace {id} deleted by {email}; {n} projects removed.` |
| `workspace_revoked` | admin revoke | `Workspace {id} revoked by admin {email}; reason: {reason}.` |
| `workspace_restored` | admin restore | `Workspace {id} restored by admin {email}; reason: {reason}.` |
| `workspace_seat_override_set` | admin seat patch | `Workspace {id} seat override set to {n} (or cleared) by admin {email}.` |
| `ownership_transferred` | transfer | `Workspace {id} ownership moved from {old} to {new} by {old}.` |
| `member_invited` | invite create | `Invite to {email} for workspace {id} as {role} by {inviter}.` |
| `invite_accepted` | invite accept | `{email} joined workspace {id} as {role}.` |
| `invite_revoked` | invite revoke | `Invite {invite_id} for workspace {id} revoked by {email}.` |
| `invite_resent` | invite resend | `Invite {invite_id} for workspace {id} resent by {email} (count {n}).` |
| `invite_expired` | lazy expiry (system) | `Invite {invite_id} for workspace {id} expired.` |
| `member_removed` | member remove / leave | `{email} removed from workspace {id} by {actor}.` / `... left workspace {id}.` |
| `member_role_changed` | role patch | `{email} role in workspace {id} changed to {role} by {actor}.` |
| `member_cap_set` | cap patch | `{email} weekly cap in workspace {id} set to {n} minutes (or cleared) by {actor}.` |
| `member_post_permission_changed` | posting patch | `{email} social posting in workspace {id} set to {true/false} by {actor}.` |
| `share_link_created` | share-link create | `Share link {link_id} for project {project_id} in workspace {id} created by {email}, expires {date}.` |
| `share_link_revoked` | share-link revoke | `Share link {link_id} revoked by {email}.` |
| `share_link_expired` | lazy expiry (system) | `Share link {link_id} expired.` |
| `workspace_migrated` | migration run | `Migration created {n} personal workspaces, moved {m} projects.` |
| `workspace_rollback` | rollback run | `Rollback removed {n} personal workspaces, restored {m} projects.` |
| `workspace_topup_granted` | workspace top-up grant (admin) | `Workspace {id} granted {n} extra minutes by admin {email}; reason: {reason}.` |
| `workspace_topup_purchased` | workspace top-up purchase (verified payment) | `Workspace {id} bought {n} extra minutes (order {order_id}).` |

`GET /api/admin/audit?source=workspaces` (existing endpoint,
existing `source` filter) returns these. No new audit endpoint is
needed beyond `GET /api/admin/workspaces/{id}/audit` (§3.6), which
is the same data filtered to one workspace.

---

## 10. Test plan

Harness (copy `backend/tests/test_referrals.py`, first ~120 lines,
exactly): each suite boots its own uvicorn on its own port, with
`ADMIN_TOKEN=<redacted>` and **every** data dir env-overridden to a
fresh temp dir (`SHORTSAGE_WORKSPACES_DATA_DIR`,
`SHORTSAGE_USAGE_LIMITS_DATA_DIR`, `SHORTSAGE_SUBSCRIPTIONS_DATA_DIR`,
`SHORTSAGE_PLANS_FILE`, `SHORTSAGE_TOPUPS_DATA_DIR`,
`SHORTSAGE_CONNECTIONS_DATA_DIR`, `SHORTSAGE_BRANDKIT_DATA_DIR`,
`SHORTSAGE_ADMIN_AUDIT_DATA_DIR`, `SHORTSAGE_RATE_LIMITS_DATA_DIR`,
`REDIS_URL=fakeredis://` where the limiter is involved). Nothing a
suite does touches the live `backend/data/` files or the live dev
servers. Admin auth is cookie-only: the suite creates the admin
credential in-process (`set_admin_credential`, same temp data dir)
and logs in, carrying the session cookie — never `X-Admin-Token`
(that header path is gone). `check(name, ok, detail)` counting,
`req(method, path, body, email, headers)` helper, `kill_stale_server(port)`
and `reset_limits()` between sections — all copied from the
referrals suite. Ports: 8171–8176 (verify free at build time;
`test_referrals.py` owns 8165 — do not reuse it). Run from
`backend/` as `python3 tests/test_workspaces.py`.

**Deep-test requirement (user order, 2026-11-25): each suite is run
10–15 times across the program, and every failure is fixed — not
skipped, not marked flaky.** A suite that fails intermittently is a
bug (almost always a race in a check-then-act section or a leaked
rate-limit bucket — reset buckets between sections and hold the
lock across the whole check+act). Keep a run log in the suite
output (`run 7/15: 42 passed, 0 failed`).

### 10.1 `backend/tests/test_workspaces.py` — core + roles + members

- Create workspace: 201, owner row exists, `seats_used` 1, kind
  `team`, name validation 422 (empty, 101 chars).
- `GET /api/workspaces` lists only the caller's rooms; a second
  user's room is absent (not 403 — absent).
- Non-member `GET /api/workspaces/{id}` → 404; member → 200.
- Rename: Owner yes, Admin yes, Editor 403, Viewer 403.
- Role matrix: every row of §2 exercised over HTTP (one test per
  action × role for the actions with an endpoint: rename, invite,
  remove, role change, cap set, posting set, project create/edit/
  delete, analyze, render, publish-with/without `can_post_social`,
  share-link create, usage read). A Viewer calling analyze gets
  403 and no reserve row is written.
- Remove: Admin cannot remove Owner (403), cannot remove another
  Admin (403), can remove Editor; Owner can remove Admin; removing
  self via the member endpoint is 403 (use leave); leave as Editor
  works, leave as Owner is 409.
- Transfer: to a non-member 422, to an Editor 409
  (`NEW_OWNER_NOT_ADMIN`), to an Admin works and the old owner
  becomes Admin; pool/usage after transfer resolves from the new
  owner.
- Delete: personal workspace 409; team workspace deletes projects
  + files (assert the source file is gone from disk) and leaves a
  tombstone; non-Owner delete 403; missing `confirm` 422.
- `seats` model: `Plan(seats=None)` validates; `Plan(seats=0)`
  refused; `PlanUpdate` with explicit `"seats": null` sets
  unlimited while an omitted `seats` leaves the value alone;
  seed migration: stored creator 1 → 2, studio-pro 1 → 5,
  enterprise 5 → `None`, admin-set creator 3 stays 3.

### 10.2 `backend/tests/test_workspace_invites.py` — invites

- Create: Owner/Admin yes, Editor 403; bad email 422; role
  `owner` 422; personal workspace 422; duplicate pending 409;
  already-member 409.
- Token: the stored record holds a SHA-256 hex, never the raw
  token (read the JSON store directly and assert); accept with the
  raw token works; accept with a wrong token 404; accept twice 409.
- Accept as existing user: member row appears with the invited
  role + `can_post_social` copied; invite flips to accepted.
- Accept as brand-new user: register, then accept with the same
  link — works; accept before registering is impossible (401) and
  the token still works afterwards.
- Email mismatch: signed in as a different email → 422
  `EMAIL_MISMATCH`, invite stays pending.
- Seat exhaustion: fill the last seat, accept → 409 `SEAT_LIMIT`,
  invite stays pending, retry after a removal succeeds.
- Expiry: invite with `expires_at` in the past (written directly
  to the store) → accept 410, list shows `expired`.
- Resend: pending invite — same token still accepts after a resend;
  expiry unchanged; 4th resend in 24 h → 429. Accepted or expired
  invite — resend mints a fresh token (old link dead, new link
  works, fresh 7-day expiry); revoked invite — resend is 409.
- Revoke: revoked token accept → 409; revoke of accepted invite →
  409.
- Email content: with SMTP unconfigured, create returns 201 with
  `email_sent: false` and the URL is returned once; with SMTP
  configured (test SMTP stub), the sent mail's subject/body match
  §6.2 (no provider names, no emojis — assert on the literal
  strings).

### 10.3 `backend/tests/test_workspace_minutes.py` — pool, caps, concurrency

- Pool: two members analyze videos; `GET /api/usage?workspace_id=`
  shows the sum under the owner's limit and week; the members'
  own `GET /api/usage` (personal) does not move.
- Pool window: the week anchor is the OWNER's `period_start`
  (set the owner's subscription start to a known date in the store
  and assert `resets_at`); a member in a different timezone does
  not shift it.
- Cap before pool: member with cap 5 min, pool with 300 remaining,
  10-min video → 422 `MEMBER_CAP_LIMIT`; member with no cap, pool
  exhausted → 422 `WEEKLY_LIMIT`. Both error shapes carry
  `{code, message, resets_at, action}`.
- Cap accounting: charge settles to actual minutes (reserve 12.5,
  charge 10 → cap used 10); failed job releases (cap used 0).
- Downgrade snapshot: owner downgrades mid-week; pool limit stays
  at the week's highest until reset (existing
  `effective_weekly_limit` behaviour, now keyed by workspace).
- Top-ups: workspace bucket bought (test-mode payment flow or
  direct `grant_topup(workspace_id=...)`) covers the shortfall
  above the pool; personal buckets are NOT spent (assert the
  member's personal bucket balance is unchanged after a workspace
  job that exceeded the pool); release refunds to the SAME
  workspace bucket; charge refunds the unspent bucket part.
- **Concurrent reserves:** 10 threads × `check_and_reserve` for
  the same workspace at once, pool 20 min, each 5 min — exactly 4
  succeed, 6 get `WEEKLY_LIMIT`, and the ledger sums to exactly
  20.00 (no overspend by a cent). Same test for the last seat:
  5 threads accepting 5 invites for 1 seat — exactly 1 member
  row, 4 get `SEAT_LIMIT`.
- Usage shape: `weekly.used` equals the sum of `members[].used`
  (assert the invariant); Viewer/Editor `GET
  /api/usage?workspace_id=` → 403; Owner/Admin → 200 with
  workspace buckets only.
- Legacy rows: a ledger row with no `workspace_id` counts toward
  the personal usage and never toward any workspace usage.

### 10.4 `backend/tests/test_workspace_share_links.py` — share links

- Create: Owner/Admin yes, Editor/Viewer 403; expiry 31 days 422;
  default expiry is 7 days; the creation response carries the URL
  once; the list response never carries a token.
- Public view: `GET /api/share/{token}` with no auth returns the
  project + clips with signed media URLs; the media URL fetches
  the clip bytes; no workspace name, no members, no usage in the
  response (assert the keys).
- Viewer limits: the public page cannot call any mutating endpoint
  (spot-check analyze → 401); source video URL is absent.
- Expiry/revoke: expired link → 404; revoked link → 404; revoking
  also kills already-minted media URLs (fetch one after revoke →
  404).
- `view_count` increments once per successful public GET.

### 10.5 `backend/tests/test_workspace_migration.py` — migration + rollback

- Migration: seed 3 users (one with projects, one without, one
  project-owner with no subscription row) + the `demo` project.
  Run `POST /api/admin/workspaces/migrate` → each user has exactly
  one personal workspace named `{local_part}'s personal workspace`;
  projects moved; `demo` unmoved with `workspace_id: null`;
  `workspace_migration.json` records the counts.
- Idempotency: run migration twice → second run returns
  `already_migrated: true`, creates nothing, moves nothing.
- Crash mid-way: delete one personal workspace from the store,
  re-run → only the missing one is recreated.
- Rollback flag: `SHORTSAGE_WORKSPACES_ENABLED=0` → workspace
  routes 503, project/usage routes behave as before Phase 7
  (assert `GET /api/usage` numbers identical to pre-migration).
- Data rollback: run rollback with confirm → personal workspaces
  gone, projects back to `workspace_id: null`,
  `workspace_migration.json` has `"rollback": true`; re-run
  migration after rollback works.
- Rollback blockers: invite someone to a personal workspace (after
  upgrading the owner so seats allow it), then rollback → 409 with
  the blocker listed, nothing removed.
- Verification checklist (§8.4, checks 1–6) as automated cases in
  this suite, not a manual list.

### 10.6 `backend/tests/test_workspace_admin.py` — admin

- List/detail: admin sees all workspaces incl. ones they are not a
  member of; search + status filter + pagination work.
- Revoke: members get 403 `WORKSPACE_REVOKED` on reads and writes;
  restore returns access; revoke without reason → 422; revoke of
  a deleted workspace → 409.
- Seat override: set 10 on a Free owner's workspace → 10 seats
  accepted; clear (`null`) → back to plan value 1; lowering below
  current members blocks the next accept, removes nobody.
- Audit: every event in §9.1 is produced by driving the real
  endpoints, then `GET /api/admin/audit?source=workspaces` contains
  each event name at least once, newest first, with no token or
  token hash in any `detail`.
- Non-admin calling any `/api/admin/workspaces/*` route → 401.

### 10.7 Browser check (manual, after the suites)

- Load the workspace page, count `/api/` requests: ≤ 4 (§3.8).
  Switch workspaces from the switcher and confirm the project list
  and usage change without a full reload.
- Invite flow end-to-end in the browser: invite → accept link →
  new account → member appears in the list.
- Share link in a logged-out browser: clips play, no dashboard
  chrome, no edit controls visible.

---

## 11. Open points / out of scope

### Out of scope for Phase 7 (decided, do not build)

- **SSO** (Google Workspace / SAML / any third-party login for
  teams). Members sign in with their own ShortSage accounts exactly
  as today. No SSO endpoints, no SSO settings page.
- **Real-time collaboration.** Two editors on the same project at
  once: last write wins. No presence, no locks, no live cursors.
- **Workspace-level billing plans.** There is no "workspace plan"
  you buy; the workspace runs on the owner's plan. No workspace
  checkout, no per-workspace subscription record.
- **Per-workspace API keys.** The public API (§`docs/public-api-*`)
  stays per-user; workspace API access is not designed here.
- **Deleting a member's personal data.** Removing a member removes
  access, not their account. Account deletion stays the existing
  per-user flow.

### Open points (could not be decided from the code — flagged, not invented)

1. **Production Postgres schema.** All stores here are JSON files,
   following the local-dev pattern of every other module. The
   production mapping (tables for workspaces / members / invites /
   share links, and whether `projects` gets a real `workspace_id`
   column or a join table) is NOT designed in this spec. It needs a
   decision before any production deploy; local dev ships first.
2. **Owner downgrades to a plan with fewer seats than the current
   member count.** E.g. a Studio Pro owner (5 seats) with 5 members
   downgrades to Creator (2 seats). This spec does NOT decide
   whether the downgrade is blocked (409 at payment time), or
   allowed with the extra members kept but new accepts blocked, or
   allowed with the newest members removed. Recommended: block with
   a plain message at payment time — but that is a recommendation,
   not a decision. Needs the user's call before the payments code
   is touched.
3. **Admin grant of workspace top-up minutes.** §4.4 notes the
   missing route (`POST /api/admin/workspaces/{id}/grant-minutes`).
   The spec does not decide whether the platform admin needs it in
   v1 or whether the workspace purchase flow is enough.
4. **Maximum workspaces per user.** This spec sets no cap: a user
   may create any number of team workspaces. If the user wants a
   cap (e.g. 5 team workspaces per user, or a per-plan cap on
   workspaces owned), it must be set before build — the code as
   specified will not enforce one.
5. **Workspace social connections — OAuth wiring and publish
   budgets. RESOLVED + BUILT 2026-11-26** (storage and permissions
   were already fixed in §1.7 and §5.6; this closes the two open
   halves): (a) the OAuth connect flow — the workspace callback
   binds the token to the WORKSPACE, not to the signed-in user's
   email: YouTube/TikTok exchange the pasted code straight into
   the workspace record (`exchange_code_for_workspace`, tokens
   stored under the workspace only, `shared_by` recorded); Meta
   issues a one-time state bound to (member, workspace)
   (`issue_state_for_workspace` / `consume_state_for_workspace`,
   10-minute single-use) and redirects back to the workspace page
   (`{APP_URL}/dashboard/workspaces/{id}?code=...&state=...`),
   where the page finishes the exchange and the member picks the
   Page. Only Owner/Admin may connect or disconnect; any member
   may read the connections list. (b) the publish budget numbers
   for a workspace — the OWNER's plan values (the default named
   here): workspace quota/budget checks run against the
   workspace's own use first (`posts_today_for_workspace`,
   `quota_used_today(..., workspace_id=...)`), with the app-wide
   Google quota as the backstop for YouTube. The publish execution
   path dispatches workspace jobs only through the workspace
   connection (`publish_jobs._default_uploader` → per-platform
   `*_as_workspace` uploaders); a workspace job with no workspace
   connection fails honestly (501 naming the workspace) instead of
   falling back to a member's personal account. Verified by
   `backend/tests/test_workspace_publish.py` (81 checks, mocked
   providers — never a real post).
6. **Admin storage overview vs. workspaces.** `GET
   /api/admin/storage/overview` counts by creator email today.
   Whether it should gain a per-workspace view, and whether a
   workspace project's bytes count toward the creator, the owner,
   or both in that view, is undecided (§5.3). The build must not
   silently double-count.
7. **Share-link source download.** V1 says rendered clips only
   (§7.2). Whether a share link should ever offer the source video
   is an open product call, not a technical one.
8. **What counts as "billing" for a workspace Admin.** §2 fixes the
   v1 reading (view usage, buy top-ups). Whether a workspace Admin
   should also see the owner's invoices or payment history is
   undecided — the spec assumes no, because invoices belong to the
   owner's account, but that is an assumption to confirm.
9. **In-flight jobs when a workspace is revoked.** V1 lets running
   jobs settle (§5.4). Whether revoke should cancel running jobs
   immediately (and release their reserves) is undecided; the
   current reading favours not destroying work in progress.
10. **Personal-workspace naming for emails whose local part is not
    a name** (e.g. `info@...`, `support@...`). The migration names
    the room `{local_part}'s personal workspace` (§8.1). That is
    the specified rule; if the user wants a different pattern
    ("My workspace", the full email), it is a one-line change, but
    it has not been asked for.

---

## Appendix A. Files to create / change (build checklist)

| File | Change |
|---|---|
| `backend/app/workspaces.py` | NEW — stores, `seat_limit_for()`, `require_member()`, `get_or_create_personal_workspace()`, invite/share-link helpers, audit helper, migration + rollback. |
| `backend/app/plans.py` | `seats: int \| None` on `Plan` / `PlanCreate` / `PlanUpdate`; `_SEED` seats 1 / 2 / 5 / `None`; `_SEAT_SEED_PREVIOUS` + migration in `seed_plans()`; backfill in `_migrate_plan_dict()`. |
| `backend/app/usage_limits.py` | Ledger rows gain `workspace_id` + `member_email`; `check_and_reserve(..., workspace_id=None)`; `check_and_reserve_for_analyze(..., workspace_id=None)`; `_used_in_window(..., workspace_id=None)`; `_used_in_window_for_member()`; `get_usage(..., workspace_id=None)`; `MEMBER_CAP_LIMIT`; workspace bucket draw via `topups` with `ws:` owner key; charge rows copy the two new fields. |
| `backend/app/topups.py` | Accept `ws:{workspace_id}` owner keys; refuse `referral` / `promo` sources for `ws:` owners. |
| `backend/app/projects.py` | `create_project(..., workspace_id=None)`; record gains `workspace_id`. |
| `backend/app/main.py` | All routes in §3; `_check_project_access()`; `POST /api/projects` gains `workspace_id`; `GET /api/projects` gains `?workspace_id=`; `GET /api/usage` gains `?workspace_id=`; `SHORTSAGE_WORKSPACES_ENABLED` gate; `GET /api/share/{token}`; admin routes in §3.6. |
| `backend/app/admin_audit.py` | `SOURCES` gains `"workspaces"`; read `workspaces_audit.log`. |
| `backend/app/brandkit.py` | `brandkit.json` gains `"workspaces"` section; workspace files under `brandkit/ws_<hash>/`; limits from owner plan for workspace kits. |
| `backend/app/connections.py` | Workspace connection files `connections/ws_<sha256(workspace_id)>.json` (+ `shared_by`, `connected_at`); same encryption. |
| `backend/app/rate_limits.py` | No new rule. (Test-only: assert the workspace page makes ≤ 4 calls, §3.8.) |
| `backend/app/email.py` | New `send_workspace_invite_email(email, workspace_name, inviter_email, role, accept_url, expires_at)` using `send_email()`. No new provider. |
| `backend/app/storage_usage.py` | Workspace usage helper (sum over a workspace's projects) used by `get_usage(..., workspace_id=...)` and the `STORAGE_FULL` gate. |
| `backend/tests/test_workspaces.py` (8171), `test_workspace_invites.py` (8172), `test_workspace_minutes.py` (8173), `test_workspace_share_links.py` (8174), `test_workspace_migration.py` (8175), `test_workspace_admin.py` (8176) | NEW suites (§10). Ports verified free at build time. |
| `backend/tests/test_workspace_publish.py` (8177) | NEW suite (§11.5, added 2026-11-26): workspace connections routes + exchange success (stubbed providers) + live workspace clip + publish job creation + workspace budgets + worker execution (stubbed uploaders) + delete cleanup. 81 checks. |
| `backend/tests/test_workspace_upload.py` (8179) | NEW suite (added 2026-11-26): upload into a workspace — editor upload with `workspace_id` lands in the workspace on the OWNER's plan (studio-pro, not the editor's starter), workspace storage grows by the file size, workspace storage limit is the owner's plan (50 GB), upload without `workspace_id` lands personal on the caller's own plan, Viewer 403 / outsider 404 / unknown workspace 404, owner upload lands in the workspace. 22 checks. |
| `frontend/src/lib/api.ts` | `Plan.seats: number \| null`; new types `Workspace`, `WorkspaceMember`, `WorkspaceInvite`, `ShareLink`, `WorkspaceSummary`, `WorkspaceUsage`; `authenticatedFetch` wrappers for every §3 route. §11.5 (2026-11-26): `WorkspaceConnection` type + `listWorkspaceConnections`, `workspaceConnectionAuthUrl`, `workspaceYoutubeExchange`, `workspaceTiktokExchange`, `workspaceMetaExchange`, `workspaceMetaSelectPage`, `disconnectWorkspaceConnection`, `workspaceTiktokCreatorInfo`. Upload into a workspace (2026-11-26): `uploadVideo` takes `workspaceId` (sent as the `workspace_id` form field); `getActiveWorkspaceId` / `setActiveWorkspaceId` (localStorage `shortsage-active-workspace`); `fetchWorkspaces` memoized per page lifetime (cleared on create/rename/delete/transfer/leave). |
| `frontend/src/components/DashboardNav.tsx` | "Workspaces" nav section + workspace switcher (the layout is `frontend/src/app/dashboard/layout.tsx`: `DashboardNav` beside `{children}` — the switcher lives in the nav, not in every page). Upload into a workspace (2026-11-26): switching also remembers the active workspace (localStorage) so the dashboard upload form targets it; landing on a workspace page makes it active the same way. |
| `frontend/src/app/dashboard/workspaces/page.tsx`, `.../workspaces/[id]/page.tsx` | NEW — list + detail (members, invites, caps, usage, share links). Page load: `summary` + project list only (§3.8). §11.5 (2026-11-26): detail page gains a Connected accounts section (team only, loaded on demand; Owner/Admin connect/disconnect, every member reads; Meta callback `?code=...&state=...` handled on the page). Upload into a workspace (2026-11-26): detail page gains an "Upload a video to this workspace" entry (Editor+ only, no new API call — sets the active workspace and opens the dashboard uploader). |
| `frontend/src/components/UploadForm.tsx` | Upload into a workspace (2026-11-26): the form targets the stored active workspace (personal by default) and says plainly where the video will land; a Viewer on the active team workspace gets a plain explanation and a disabled button (the server would refuse with 403 anyway); workspace uploads skip the personal-usage client-side blocks and rely on the server's honest 422s, since the owner's pool governs. |
| `frontend/src/app/dashboard/projects/[id]/page.tsx` | §11.5 (2026-11-26): the publish form names the real workspace account for team projects (from the workspace connections list) and says plainly when none is connected; TikTok creator info and the Facebook Page come from the workspace connection. |
| `frontend/src/app/invite/accept/page.tsx`, `frontend/src/app/share/[token]/page.tsx` | NEW — accept page (signed-in) and public share view (no auth). |
| `frontend/src/app/handrika/workspaces/page.tsx` | NEW — admin list / detail / revoke / restore / seat override / migration panel. |
| `docs/ARCHITECTURE.md` | Section D gains the §3 routes; Rate limits section notes the ≤ 4-call workspace page rule; section H gains "P7: Team workspaces". |

## Appendix B. UI copy (exact strings the build must use)

No emojis, no provider names, plain simple language. These strings
are part of the spec — the build copies them, it does not reword
them.

- Workspace list heading: "Workspaces"
- Create: "New workspace" / placeholder "Workspace name"
- Seats line: "3 of 5 seats used" / "Unlimited seats" (when limit is `null`)
- Full: "This workspace is full. Ask the owner to remove a member or upgrade the plan."
- Cap hit: "You have used X of your Y minutes for this week in this workspace. Your weekly allowance renews on {date}. Ask a workspace admin to raise your allowance."
- Invite button: "Invite member"; role labels: "Admin — can manage members and billing", "Editor — can edit and publish", "Viewer — can only view"
- Posting permission label: "Can post to social accounts"
- Share link: "Share link — anyone with this link can view this project. The link expires on {date}."
- Delete workspace confirm: "Delete this workspace? All projects, files and extra minutes in this workspace will be lost. This cannot be undone."
- Owner leave: "Transfer ownership first. The owner cannot leave a workspace."
- Usage heading: "Minutes this week" (pool), "Extra minutes" (workspace buckets), "Your weekly allowance" (member cap)

# ShortSage versioning

## One source of truth

The version number lives in ONE place: the `VERSION` file at the
repo root. It is a semantic version (`MAJOR.MINOR.PATCH`, with an
optional prerelease tag, e.g. `0.6.0-phase6`).

- The backend reads it at startup (`backend/app/version_info.py`)
  and reports it on `GET /api/version` and `GET /api/health`.
- The frontend reads the same file at build time
  (`frontend/next.config.mjs` → `NEXT_PUBLIC_APP_VERSION`).
- Every release manifest (`version.json`) records it, together with
  the git commit, the build time, who deployed, and the SHA-256 hash
  of every shipped file.

There is no hardcoded version string in the app. If a version
number appears anywhere else, that is a bug — fix it by deleting
the duplicate, never by editing both places.

## How to make a new version number

1. Edit `VERSION` (one line, e.g. `0.7.0`).
2. Add an entry at the top of `CHANGELOG.md` under `Unreleased`
   (or start a new `## <version>` section), listing what changed.
3. Commit. The manifest is generated at deploy time by
   `scripts/build_manifest.py` — never hand-write `version.json`.

Rules for picking the number:

| Change | Bump |
|---|---|
| Bug fix, no new feature | PATCH (`0.6.0` → `0.6.1`) |
| New feature, backwards compatible | MINOR (`0.6.0` → `0.7.0`) |
| Breaking change (API, plans, data shape) | MAJOR (`0.6.0` → `1.0.0`) |

While the app is pre-launch, prerelease tags are allowed
(`0.6.0-phase6`, `0.7.0-beta`). **The public launch version is
`1.0.0` — it is NOT stamped yet. It is stamped at launch time,
when everything is built and ready for public, by editing
`VERSION` to `1.0.0` and adding the `## 1.0.0` changelog entry.**

## How a version is verified (not just the git commit)

A git commit alone does not prove what is running — a deploy can
check out the right commit and still ship the wrong files (a bad
copy, a tampered file, a stale build). So a release is identified
by TWO things, both checked by `scripts/deploy.sh` before traffic
is switched:

1. **The version number** — the deploy refuses to run when
   `--version` disagrees with the source `VERSION` file, and after
   the switch `GET /api/version` must report the new number.
2. **The files** — `version.json` lists every shipped file with its
   SHA-256 hash. `scripts/verify_manifest.py` recomputes the hashes
   on disk; any mismatch or missing file refuses the deploy and the
   old version stays live.

`GET /api/version` also reports the commit, the build time, the
file count and the manifest hash summary, so anyone can check what
is live without shell access.

## Rollback rules

- A rollback restores the previous release directory and restarts
  the services on it. It is **code only**.
- **Data is never rolled back.** Projects, uploads, payments,
  subscriptions, credits and accounts live in the shared data
  directory outside the release dirs, and no deploy or rollback
  script ever touches them.
- Every deploy, rollback and auto-rollback is recorded in the
  release history (`GET /api/admin/releases`, page
  `/handrika/releases`).
- If a new version fails its health or version checks within 5
  minutes of deploying, the post-deploy watch rolls the site back
  automatically and notifies the admin inbox.
- The last 3 releases are kept on disk. Older ones are pruned by
  `scripts/deploy.sh` after a successful deploy.

# ShortSage changelog

Every release gets one entry here. The version number in `VERSION`
is the single source of truth — the backend and the frontend both
read it, and every release manifest (`version.json`) records it.
See `docs/VERSIONING.md` for the bump process.

## Unreleased

- VPS update + rollback system: release directories, atomic symlink
  switch, manifest verification (SHA-256), auto-rollback, admin
  releases page. (In staging; not yet deployed anywhere.)

## 0.6.0-phase6

- Phase 6: credits + payments (Razorpay auto-pay), weekly-only
  limits, plans v2 + launch offer, referral/profile/watermark
  fixes, transcription fixes, ember UI, cookie-only admin auth.

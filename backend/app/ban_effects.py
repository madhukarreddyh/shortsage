"""Ban effects (redesign 2026-11-27): what happens, besides the ban
row itself, when an admin bans an account.

A banned user cannot use the app or API, cannot publish or schedule,
and their subscription + autopay are stopped (the Refund policy
applies — a refund is an admin action through the gateway, it is not
taken here). API keys and scheduled posts are revoked. Data export,
account deletion requests and invoices stay available (those
endpoints resolve identity with allow_banned=True).

Every step is best-effort and audited: a failure in one step never
blocks the others, and the ban row itself is never rolled back.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def apply_ban_effects(email: str, admin_email: str | None = None) -> dict:
    """Stop the subscription/autopay, revoke API keys, cancel
    scheduled posts. Returns a per-step summary."""
    email = (email or "").strip().lower()
    from . import anticheat as anticheat_mod

    summary: dict = {"subscription": "skipped", "api_keys_revoked": 0,
                     "scheduled_posts_cancelled": 0}
    # 1. Subscription + autopay: cancel at the gateway (best effort)
    # and drop the local plan to Free immediately.
    try:
        from . import razorpay_billing as razorpay_mod
        try:
            razorpay_mod.cancel(email)
            summary["subscription"] = "cancelled_at_gateway"
        except Exception as e:  # noqa: BLE001 - no active sub, or gateway down
            summary["subscription"] = f"gateway_cancel_failed: {str(e)[:120]}"
    except Exception as e:  # noqa: BLE001
        logger.warning("ban effects: razorpay import failed: %s", e)
    try:
        from . import subscriptions as subscriptions_mod
        subscriptions_mod.cancel_to_free(email, actor=f"ban:{admin_email or 'admin'}")
        if summary["subscription"] == "skipped":
            summary["subscription"] = "dropped_to_free"
    except Exception as e:  # noqa: BLE001
        logger.warning("ban effects: cancel_to_free failed for %s: %s", email, e)
        if summary["subscription"] == "skipped":
            summary["subscription"] = f"failed: {str(e)[:120]}"
    # 2. API keys: revoke every active key owned by the account.
    try:
        from . import api_v1 as api_v1_mod
        summary["api_keys_revoked"] = api_v1_mod.revoke_all_keys_for_user(email)
    except Exception as e:  # noqa: BLE001
        logger.warning("ban effects: api key revoke failed for %s: %s", email, e)
    # 3. Scheduled posts: cancel every scheduled publish job.
    try:
        from . import publish_jobs as publish_jobs_mod
        summary["scheduled_posts_cancelled"] = publish_jobs_mod.cancel_scheduled_for_user(email)
    except Exception as e:  # noqa: BLE001
        logger.warning("ban effects: scheduled-post cancel failed for %s: %s", email, e)
    anticheat_mod.audit("ban_effects_applied", admin_email or "admin", email,
                        f"Ban effects: {summary}.", admin_email=admin_email)
    return summary

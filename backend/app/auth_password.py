"""Strong password policy for ShortSage.

Rules (user-locked 2026-11-21): at least 8 characters, at least 1
uppercase letter, at least 1 lowercase letter, at least 1 digit, and
at least 1 special character. Also rejected: passwords equal to the
email/username, well-known common passwords, one repeated character,
and a run of 3+ sequential characters (e.g. "123", "abc", "987", "xyz"),
a character repeated 3+ times ("aaa", "111"), or a keyboard row
("qwerty", "asdf"). Numbers must look RANDOM — "Reddy@31165743689"
passes, "Reddy@123456" does not.

The password itself is NEVER logged or stored by this module — only
booleans about which rules passed.
"""
import re

MIN_LENGTH = 8
RECOMMENDED_LENGTH = 10
SPECIALS = set("!@#$%^&*()_+-=[]{}|;':\",./<>?`~\\")

COMMON_PASSWORDS = {
    "password", "password1", "password123", "12345678", "123456789",
    "1234567890", "qwerty", "qwerty123", "abc123", "1234567", "11111111",
    "iloveyou", "admin123", "letmein", "welcome1", "shortsage",
    "shortsage123", "changeme", "passw0rd", "123123123", "00000000",
}

KEYBOARD_ROWS = ("qwerty", "qwer", "asdf", "zxcv", "qaz", "wsx", "1qaz", "zaq")

RULES = [
    ("min_length", "At least 8 characters"),
    ("uppercase", "At least 1 capital letter (A-Z)"),
    ("lowercase", "At least 1 small letter (a-z)"),
    ("digit", "At least 1 number (0-9)"),
    ("special", "At least 1 special character (!@#$%^&* etc.)"),
    ("not_common", "Not a common password"),
    ("not_identity", "Not your email or name"),
    ("not_repeated", "No character repeated 3+ times (aaa, 111)"),
    ("not_sequential", "No sequential numbers or letters (no 123, abc, 987, xyz) — use random numbers"),
    ("not_keyboard", "No keyboard rows (qwerty, asdf)"),
]


def check_rules(password: str, identity: str | None = None) -> dict[str, bool]:
    """Per-rule booleans. ``identity`` is an email/name to reject equality
    with (compared case-insensitively, never stored)."""
    pw = password or ""
    lowered = pw.lower()
    identity_norm = (identity or "").strip().lower()
    identity_local = identity_norm.split("@")[0] if "@" in identity_norm else identity_norm
    # Sequential: ANY 3 in a row, ascending or descending, letters
    # (case-insensitive) or digits — 123, 234, 987, abc, bcd, xyz, zyx.
    has_sequence = False
    for i in range(len(pw) - 2):
        chunk = lowered[i : i + 3]
        if all(chunk[j].isalnum() and ord(chunk[j + 1]) - ord(chunk[j]) == 1 for j in range(2)):
            has_sequence = True
        if all(chunk[j].isalnum() and ord(chunk[j + 1]) - ord(chunk[j]) == -1 for j in range(2)):
            has_sequence = True
    # Repeated run: the same character 3+ times in a row (aaa, 111).
    has_repeat_run = bool(re.search(r"(.)\1\1", pw))
    return {
        "min_length": len(pw) >= MIN_LENGTH,
        "uppercase": any(c.isupper() for c in pw),
        "lowercase": any(c.islower() for c in pw),
        "digit": any(c.isdigit() for c in pw),
        "special": any(c in SPECIALS for c in pw),
        "not_common": lowered not in COMMON_PASSWORDS,
        "not_identity": not (
            identity_norm and (lowered == identity_norm or (identity_local and lowered == identity_local))
        ),
        "not_repeated": not has_repeat_run,
        "not_sequential": not has_sequence,
        "not_keyboard": not any(row in lowered for row in KEYBOARD_ROWS),
    }


def strength(password: str, identity: str | None = None) -> dict:
    """Score + label + per-rule results, for the frontend meter.
    Score: 1 point per core rule (length, upper, lower, digit, special)
    + 1 bonus point for 10+ characters. weak < 4, fair = 4, strong = 5-6."""
    rules = check_rules(password, identity)
    core = ["min_length", "uppercase", "lowercase", "digit", "special"]
    score = sum(1 for r in core if rules[r])
    if len(password or "") >= RECOMMENDED_LENGTH and rules["min_length"]:
        score += 1
    # A password that fails ANY rule can never be "strong" — cap the
    # score so a sequential/common password shows at most "fair".
    if not all(rules.values()):
        score = min(score, 4)
    label = "weak" if score < 4 else "fair" if score == 4 else "strong"
    missing = [label_text for key, label_text in RULES if not rules[key]]
    return {"score": score, "max_score": 6, "label": label, "rules": rules, "missing": missing}


def validate_password(password: str, identity: str | None = None) -> None:
    """Raise ValueError naming the exact missing rule(s) when the
    password fails. Never a generic error — the caller turns this into
    a 422 with this message."""
    if password is None or not isinstance(password, str):
        raise ValueError("Password is required.")
    if len(password) > 128:
        raise ValueError("Password must be at most 128 characters.")
    result = strength(password, identity)
    if result["missing"]:
        detail = "Weak password: " + "; ".join(result["missing"]) + "."
        if not result["rules"]["not_sequential"]:
            detail += " Don't use sequential numbers like 123 or letters like abc — use random numbers."
        raise ValueError(detail)

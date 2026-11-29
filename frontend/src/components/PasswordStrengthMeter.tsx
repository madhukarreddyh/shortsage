'use client';

// Live password strength meter + checklist. Rules mirror the backend
// (backend/app/auth_password.py) exactly: 8+ chars, 1 capital, 1 small,
// 1 number, 1 special character — plus the anti-pattern checks.
export type PasswordRules = {
  min_length: boolean; uppercase: boolean; lowercase: boolean;
  digit: boolean; special: boolean; not_common: boolean;
  not_identity: boolean; not_repeated: boolean; not_sequential: boolean;
  not_keyboard: boolean;
};

const KEYBOARD_ROWS = ['qwerty', 'qwer', 'asdf', 'zxcv', 'qaz', 'wsx', '1qaz', 'zaq'];

const COMMON = new Set([
  'password', 'password1', 'password123', '12345678', '123456789',
  '1234567890', 'qwerty', 'qwerty123', 'abc123', '1234567', '11111111',
  'iloveyou', 'admin123', 'letmein', 'welcome1', 'shortsage',
  'shortsage123', 'changeme', 'passw0rd', '123123123', '00000000',
]);

export function checkPasswordRules(password: string, identity?: string): PasswordRules {
  const pw = password || '';
  const lowered = pw.toLowerCase();
  const id = (identity || '').trim().toLowerCase();
  const local = id.includes('@') ? id.split('@')[0] : id;
  // Sequential: ANY 3 in a row, ascending or descending — 123, 987, abc, xyz.
  let sequential = false;
  for (let i = 0; i <= pw.length - 3; i++) {
    const c = lowered.slice(i, i + 3);
    const asc = [...c].every((ch, j) => j === 0 || (/[a-z0-9]/.test(ch) && ch.charCodeAt(0) - c.charCodeAt(j - 1) === 1));
    const desc = [...c].every((ch, j) => j === 0 || (/[a-z0-9]/.test(ch) && ch.charCodeAt(0) - c.charCodeAt(j - 1) === -1));
    if ((asc || desc) && /[a-z0-9]/.test(c[0])) sequential = true;
  }
  return {
    min_length: pw.length >= 8,
    uppercase: /[A-Z]/.test(pw),
    lowercase: /[a-z]/.test(pw),
    digit: /[0-9]/.test(pw),
    special: /[!@#$%^&*()_+\-=[\]{}|;':",./<>?`~\\]/.test(pw),
    not_common: !COMMON.has(lowered),
    not_identity: !(id && (lowered === id || (local && lowered === local))),
    not_repeated: !/(.)\1\1/.test(pw),
    not_sequential: !sequential,
    not_keyboard: !KEYBOARD_ROWS.some((row) => lowered.includes(row)),
  };
}

export function passwordScore(password: string, identity?: string): { score: number; label: 'weak' | 'fair' | 'strong'; rules: PasswordRules } {
  const rules = checkPasswordRules(password, identity);
  let score = ['min_length', 'uppercase', 'lowercase', 'digit', 'special'].filter((k) => rules[k as keyof PasswordRules]).length;
  if (password.length >= 10 && rules.min_length) score += 1;
  // A password failing ANY rule can never be "strong" — cap at "fair".
  if (!Object.values(rules).every(Boolean)) score = Math.min(score, 4);
  return { score, label: score < 4 ? 'weak' : score === 4 ? 'fair' : 'strong', rules };
}

export function passwordIsStrong(password: string, identity?: string): boolean {
  return Object.values(checkPasswordRules(password, identity)).every(Boolean);
}

const CHECKS: { key: keyof PasswordRules; label: string }[] = [
  { key: 'min_length', label: 'At least 8 characters (10+ is stronger)' },
  { key: 'uppercase', label: 'At least 1 capital letter (A-Z)' },
  { key: 'lowercase', label: 'At least 1 small letter (a-z)' },
  { key: 'digit', label: 'At least 1 number (0-9)' },
  { key: 'special', label: 'At least 1 special character (!@#$%^&*)' },
  { key: 'not_sequential', label: 'No sequential numbers/letters (no 123, abc, 987) — use random numbers' },
];

export default function PasswordStrengthMeter({ password, identity }: { password: string; identity?: string }) {
  if (!password) return null;
  const { score, label, rules } = passwordScore(password, identity);
  const barColor = label === 'weak' ? 'bg-red-500' : label === 'fair' ? 'bg-amber-400' : 'bg-green-500';
  const labelColor = label === 'weak' ? 'text-red-300' : label === 'fair' ? 'text-amber-300' : 'text-green-300';
  const failed = CHECKS.filter((c) => !rules[c.key]);
  return (
    <div className="mt-2 space-y-2" aria-live="polite">
      <div className="flex items-center justify-between text-xs">
        <span className="text-gray-400">Password strength</span>
        <span className={`font-semibold capitalize ${labelColor}`}>{label} ({score}/6)</span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-[var(--ss-raised)]" role="progressbar" aria-valuenow={score} aria-valuemin={0} aria-valuemax={6}>
        <div className={`h-full rounded-full ${barColor} transition-all`} style={{ width: `${(score / 6) * 100}%` }} />
      </div>
      <ul className="space-y-1 text-xs">
        {CHECKS.map((c) => (
          <li key={c.key} className={rules[c.key] ? 'text-green-300' : 'text-gray-400'}>
            {rules[c.key] ? '✓' : '○'} {c.label}
          </li>
        ))}
        {(!rules.not_common || !rules.not_identity || !rules.not_repeated || !rules.not_keyboard) && (
          <li className="text-red-300">✗ Avoid common passwords, your email/name, one character repeated 3+ times, or keyboard rows like qwerty.</li>
        )}
        {failed.length === 0 && <li className="font-semibold text-green-300">✓ Strong password — all rules passed.</li>}
      </ul>
    </div>
  );
}

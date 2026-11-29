'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { Eye, EyeOff } from 'lucide-react';
import { adminLogin, adminMe, adminLogout } from '@/lib/api';

export default function AdminLogin() {
  const router = useRouter();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  // Optional admin 2FA (TOTP, default off): when it is on, the
  // login needs the 6-digit code from the authenticator app too.
  // The field is always shown — the server only asks for the code
  // when 2FA is on, and answers 401 "Invalid or missing
  // two-factor code." when it is needed but wrong or missing.
  const [totpCode, setTotpCode] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [signedIn, setSignedIn] = useState('');

  useEffect(() => {
    adminMe().then((me) => { if (me.email) setSignedIn(me.email); }).catch(() => {});
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError('');
    try {
      await adminLogin(email.trim(), password, totpCode.trim() || undefined);
      router.replace('/handrika');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Admin login failed.');
    }
    setBusy(false);
  }

  async function logOut() {
    await adminLogout();
    setSignedIn('');
    setEmail('');
    setPassword('');
    setTotpCode('');
  }

  return (
    <div className="admin-theme relative flex min-h-screen items-center justify-center overflow-hidden bg-[var(--ss-canvas)] px-4 py-10">
      <div className="relative w-full max-w-md">
        <div className="text-center">
          <img src="/logo-lockup.png" alt="ShortSage" width={180} height={180} className="mx-auto w-44" />
          <p className="chip chip-brand mt-6 uppercase tracking-wide">
            <span aria-hidden="true" className="h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--ss-accent)]" />
            Admin area
          </p>
          <h1 className="page-title mt-4">Admin sign-in</h1>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">This is the separate admin login — not the user sign-in. Only the admin email and password work here.</p>
        </div>

        {signedIn ? (
          <div className="card mt-8 p-5 text-center">
            <p className="text-sm text-[var(--ss-text)]">Signed in as <strong>{signedIn}</strong>.</p>
            <div className="mt-5 flex justify-center gap-3">
              <button className="btn-primary" onClick={() => router.push('/handrika')}>Go to admin</button>
              <button className="btn-ghost" onClick={logOut}>Log out</button>
            </div>
            <p className="mt-4 text-xs text-[var(--ss-faint)]">Sign in once — it stays signed in on this device until you log out.</p>
          </div>
        ) : (
          <form className="card relative mt-8 space-y-4 p-6" onSubmit={submit}>
            <div>
              <label className="label" htmlFor="admin-email">Admin email</label>
              <input id="admin-email" type="email" className="input" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="admin email" autoComplete="username" required />
            </div>
            <div>
              <label className="label" htmlFor="admin-password">Admin password</label>
              <div className="relative">
                <input id="admin-password" type={showPassword ? 'text' : 'password'} className="input pr-11" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="admin password" autoComplete="current-password" required />
                <button
                  type="button"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  onClick={() => setShowPassword((v) => !v)}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1.5 text-[var(--ss-muted)] hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)]"
                >
                  {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                </button>
              </div>
            </div>
            <div>
              <label className="label" htmlFor="admin-totp">Two-factor code (only if 2FA is on)</label>
              <input id="admin-totp" type="text" className="input tracking-[0.4em] text-center text-xl" inputMode="numeric" maxLength={6} autoComplete="one-time-code" value={totpCode} onChange={(e) => setTotpCode(e.target.value.replace(/\D/g, ''))} placeholder="••••••" />
              <p className="mt-1 text-xs text-[var(--ss-faint)]">Leave this blank unless two-factor authentication is switched on for the admin (see Security). When it is on, enter the 6-digit code from your authenticator app.</p>
            </div>
            {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
            <button className="btn-primary w-full justify-center" type="submit" disabled={busy}>{busy ? 'Signing in…' : 'Sign in as admin'}</button>
            <p className="text-center text-xs text-[var(--ss-faint)]">5 wrong tries lock admin logins for 10 minutes. The password is never shown anywhere after it is set.</p>
          </form>
        )}
        <p className="mt-6 text-center text-sm text-[var(--ss-faint)]"><a href="/" className="text-[var(--ss-accent-text)] underline">← Back to ShortSage</a></p>
      </div>
    </div>
  );
}

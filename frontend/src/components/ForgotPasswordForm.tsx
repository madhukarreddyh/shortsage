'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { Turnstile } from '@marsidev/react-turnstile';
import { authErrorMessage, authRequest, fetchTurnstileSiteKey } from '@/lib/api';
import PasswordStrengthMeter, { passwordIsStrong } from '@/components/PasswordStrengthMeter';

type Step = 'email' | 'choose' | 'pin' | 'code' | 'new' | 'done';

/** Forgot password: email -> choose a method -> verify -> new password.
 * Methods come from the server (admin toggles): the 4-digit recovery
 * PIN works with no email at all; the 6-digit email code needs SMTP.
 * PIN: 5 wrong tries lock it for 10 minutes. Code: 10 minutes,
 * single-use, 5 wrong tries. New password must pass the strong policy. */
export default function ForgotPassword() {
  const [step, setStep] = useState<Step>('email');
  const [email, setEmail] = useState('');
  const [methods, setMethods] = useState<string[]>([]);
  const [pin, setPin] = useState('');
  const [code, setCode] = useState('');
  const [resetToken, setResetToken] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  // Cloudflare Turnstile bot check (email step only): undefined =
  // site key still loading, null = not configured (no widget, no
  // check), a string = configured (widget renders, token required).
  const [turnstileSiteKey, setTurnstileSiteKey] = useState<string | null | undefined>(undefined);
  const [turnstileToken, setTurnstileToken] = useState('');
  const [turnstileNonce, setTurnstileNonce] = useState(0);
  const turnstileRequired = typeof turnstileSiteKey === 'string' && turnstileSiteKey.length > 0;

  useEffect(() => {
    fetchTurnstileSiteKey().then(setTurnstileSiteKey).catch(() => setTurnstileSiteKey(null));
  }, []);

  const stepLabel = step === 'email' ? '1 of 4 — Your email' : step === 'choose' ? '2 of 4 — Choose how to verify' : step === 'pin' || step === 'code' ? '3 of 4 — Verify it is you' : step === 'new' ? '4 of 4 — New password' : 'Done';

  async function sendEmail(e: React.FormEvent) {
    e.preventDefault();
    if (!/.+@.+\..+/.test(email)) { setError('Please enter a valid email address.'); return; }
    if (turnstileRequired && !turnstileToken) { setError('Please complete the security check below before continuing.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await authRequest('/api/auth/forgot-password', { email, ...(turnstileToken ? { turnstile_token: turnstileToken } : {}) });
      if (!res.ok) {
        setError(authErrorMessage(res));
        // A Turnstile token is single-use: after a failed send the
        // widget must produce a fresh one, so remount it.
        if (turnstileRequired) { setTurnstileToken(''); setTurnstileNonce((n) => n + 1); }
        return;
      }
      const m = Array.isArray((res.data as { methods?: unknown }).methods) ? (res.data as { methods: string[] }).methods : [];
      setMethods(m);
      setMessage(res.detail);
      if (m.length === 1) setStep(m[0] === 'pin' ? 'pin' : 'code');
      else if (m.length > 1) setStep('choose');
      else setError('No recovery method is available right now. Contact support.');
    } catch {
      // Network/CORS failure must never leave the button stuck on
      // "Sending…" — the user gets a plain message instead.
      setError('Could not reach the server. Check your connection and try again.');
    } finally {
      setBusy(false);
    }
  }

  async function verifyPin(e: React.FormEvent) {
    e.preventDefault();
    if (!/^\d{4}$/.test(pin.trim())) { setError('Enter your 4-digit PIN.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await authRequest('/api/auth/verify-pin', { email, pin: pin.trim() });
      if (res.ok) {
        setResetToken(String((res.data as { reset_token?: unknown }).reset_token ?? ''));
        setMessage(res.detail);
        setStep('new');
      } else setError(authErrorMessage(res));
    } catch {
      setError('Could not reach the server. Check your connection and try again.');
    } finally {
      setBusy(false);
    }
  }

  async function verifyCode(e: React.FormEvent) {
    e.preventDefault();
    if (!/^\d{6}$/.test(code.trim())) { setError('Enter the 6-digit code from your email.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await authRequest('/api/auth/verify-reset-code', { email, code: code.trim() });
      if (res.ok) { setMessage(res.detail); setStep('new'); } else setError(authErrorMessage(res));
    } catch {
      setError('Could not reach the server. Check your connection and try again.');
    } finally {
      setBusy(false);
    }
  }

  async function resetPassword(e: React.FormEvent) {
    e.preventDefault();
    if (!passwordIsStrong(newPassword, email)) { setError('Your new password is not strong enough — complete the checklist below.'); return; }
    if (newPassword !== confirm) { setError('The two passwords do not match.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      const body = resetToken ? { email, pin_reset_token: resetToken, new_password: newPassword } : { email, code: code.trim(), new_password: newPassword };
      const res = await authRequest('/api/auth/reset-password', body);
      if (res.ok) { setMessage(res.detail); setStep('done'); } else setError(authErrorMessage(res));
    } catch {
      setError('Could not reach the server. Check your connection and try again.');
    } finally {
      setBusy(false);
    }
  }

  const strong = passwordIsStrong(newPassword, email);
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 text-center">
      <h1 className="animate-fade-up text-3xl font-bold md:text-4xl">Forgot password?</h1>
      <p className="animate-fade-up-2 mt-3 text-gray-400">Reset it with your 4-digit PIN, or with a 6-digit code sent to your email.</p>
      <div className="card animate-fade-up mx-auto mt-8 w-full max-w-md p-6 text-left md:p-8">
        <p className="mb-4 text-xs font-semibold tracking-wide text-gray-400">Step {stepLabel}</p>
        {step === 'email' && (
          <form onSubmit={sendEmail} className="space-y-4" noValidate>
            <div><label className="label" htmlFor="fp-email">Email</label><input id="fp-email" type="email" className="input" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} /></div>
            {turnstileRequired && (
              <div className="flex justify-center">
                <Turnstile
                  key={turnstileNonce}
                  siteKey={turnstileSiteKey as string}
                  onSuccess={(token) => setTurnstileToken(token)}
                  onError={() => setTurnstileToken('')}
                  onExpire={() => setTurnstileToken('')}
                  options={{ theme: 'dark' }}
                />
              </div>
            )}
            {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
            <button className="btn-primary w-full justify-center" type="submit" disabled={busy || (turnstileRequired && !turnstileToken)}>{busy ? 'Checking…' : 'Continue'}</button>
            {turnstileRequired && !turnstileToken && (
              <p className="text-center text-xs text-gray-500">Complete the security check above to continue.</p>
            )}
          </form>
        )}
        {step === 'choose' && (
          <div className="space-y-3">
            {message && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
            {methods.includes('pin') && <button type="button" className="btn-primary w-full justify-center" onClick={() => setStep('pin')}>Use my 4-digit PIN</button>}
            {methods.includes('email_code') && <button type="button" className="btn-ghost w-full justify-center" onClick={() => setStep('code')}>Email me a 6-digit code</button>}
            {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
            <button type="button" className="btn-ghost w-full justify-center" onClick={() => setStep('email')}>Use a different email</button>
          </div>
        )}
        {step === 'pin' && (
          <form onSubmit={verifyPin} className="space-y-4" noValidate>
            <div><label className="label" htmlFor="fp-pin">Your 4-digit PIN</label><input id="fp-pin" type="password" className="input tracking-[0.4em] text-center text-xl" inputMode="numeric" maxLength={4} autoComplete="off" value={pin} onChange={(e) => setPin(e.target.value.replace(/\D/g, ''))} placeholder="••••" /></div>
            <p className="text-xs text-gray-500">The PIN you created at signup. 5 wrong tries lock it for 10 minutes.</p>
            {message && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
            {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
            <button className="btn-primary w-full justify-center" type="submit" disabled={busy}>{busy ? 'Checking…' : 'Verify PIN'}</button>
            {methods.includes('email_code') && <button type="button" className="btn-ghost w-full justify-center" onClick={() => setStep('code')} disabled={busy}>Use the email code instead</button>}
            <button type="button" className="btn-ghost w-full justify-center" onClick={() => setStep('email')} disabled={busy}>Use a different email</button>
          </form>
        )}
        {step === 'code' && (
          <form onSubmit={verifyCode} className="space-y-4" noValidate>
            <div><label className="label" htmlFor="fp-code">6-digit code</label><input id="fp-code" className="input tracking-[0.4em] text-center text-xl" inputMode="numeric" maxLength={6} autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} placeholder="123456" /></div>
            <p className="text-xs text-gray-500">Code sent to <strong>{email}</strong>. Check spam if you don&apos;t see it. Wrong code 5 times locks it — request a new one.</p>
            {message && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
            {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
            <button className="btn-primary w-full justify-center" type="submit" disabled={busy}>{busy ? 'Checking…' : 'Verify code'}</button>
            {methods.includes('pin') && <button type="button" className="btn-ghost w-full justify-center" onClick={() => setStep('pin')} disabled={busy}>Use my 4-digit PIN instead</button>}
            <button type="button" className="btn-ghost w-full justify-center" onClick={() => setStep('email')} disabled={busy}>Use a different email</button>
          </form>
        )}
        {step === 'new' && (
          <form onSubmit={resetPassword} className="space-y-4" noValidate>
            <p className="text-sm font-semibold">Set your new password</p>
            <div><label className="label" htmlFor="fp-new">New password</label><input id="fp-new" type="password" className="input" autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} />
            <PasswordStrengthMeter password={newPassword} identity={email} /></div>
            <div><label className="label" htmlFor="fp-confirm">Confirm new password</label><input id="fp-confirm" type="password" className="input" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} /></div>
            {message && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
            {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
            <button className="btn-primary w-full justify-center" type="submit" disabled={busy || !strong || newPassword !== confirm}>{busy ? 'Resetting…' : 'Reset password'}</button>
            {!strong && newPassword.length > 0 && <p className="mt-2 text-center text-xs text-gray-500">Complete the password checklist to continue.</p>}
          </form>
        )}
        {step === 'done' && (
          <div role="status">
            <h2 className="text-xl font-bold">Password reset</h2>
            <p className="mt-2 text-sm text-gray-300">{message}</p>
            <p className="mt-2 text-xs text-gray-500">Your old code and PIN reset cannot be used again.</p>
            <Link href="/login" className="btn-primary mt-4 inline-flex w-full justify-center">Log in with your new password</Link>
          </div>
        )}
      </div>
      <p className="mt-4 text-sm text-gray-400"><Link href="/login" className="text-violet-300 underline">Back to log in</Link></p>
    </div>
  );
}

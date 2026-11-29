'use client';
import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { staffLogin, staffTotpSetup, staffTotpEnable, staffTotpLogin, staffSaveToken, staffVerifyEmailRequest, staffVerifyEmailConfirm, ApiError } from '@/lib/api';

/** Staff sign-in (/staff only — never /handrika). Flow: email +
 *  password, then either a 2FA setup step (first time: show the
 *  secret, the member saves it in their authenticator app and
 *  enters a code) or a 2FA code step. A member blocked by email
 *  verification gets a code here and confirms it, then signs in. */
export default function StaffLogin() {
  const router = useRouter();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [step, setStep] = useState<'login' | 'setup' | 'code' | 'email-verify'>('login');
  const [pending, setPending] = useState('');
  const [secret, setSecret] = useState('');
  const [code, setCode] = useState('');
  const [verifyCode, setVerifyCode] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function submitLogin() {
    setBusy(true); setError(''); setMessage('');
    try {
      const d = await staffLogin(email, password);
      if (d.token) { staffSaveToken(d.token); router.replace('/staff'); return; }
      if (!d.pending_token) { setError('Sign-in failed. Try again.'); return; }
      setPending(d.pending_token);
      if (d.totp_setup_required) {
        const s = await staffTotpSetup(d.pending_token);
        setSecret(s.secret);
        setStep('setup');
      } else {
        setStep('code');
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Sign-in failed.';
      if (/Email verification is required/i.test(msg)) {
        setStep('email-verify');
        setError('');
        setMessage('Your email is not verified yet. Request a code and enter it below.');
      } else {
        setError(msg);
      }
    }
    setBusy(false);
  }

  async function submitSetup() {
    setBusy(true); setError('');
    try {
      const d = await staffTotpEnable(pending, code);
      staffSaveToken(d.token);
      router.replace('/staff');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'That code did not work.');
    }
    setBusy(false);
  }

  async function submitCode() {
    setBusy(true); setError('');
    try {
      const d = await staffTotpLogin(pending, code);
      staffSaveToken(d.token);
      router.replace('/staff');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'That code did not work.');
    }
    setBusy(false);
  }

  async function requestEmailCode() {
    setBusy(true); setError(''); setMessage('');
    try {
      const d = await staffVerifyEmailRequest(email);
      setMessage(d.detail || 'Code sent. Check your email.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send the code.');
    }
    setBusy(false);
  }

  async function confirmEmailCode() {
    setBusy(true); setError('');
    try {
      await staffVerifyEmailConfirm(email, verifyCode);
      setMessage('Email verified. Sign in now.');
      setStep('login');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'That code did not work.');
    }
    setBusy(false);
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--ss-canvas)] px-4 text-white">
      <div className="w-full max-w-sm rounded-xl border border-[#23252c] bg-[#15161b] p-6">
        <h1 className="text-xl font-semibold">Staff sign-in</h1>
        <p className="mt-1 text-sm text-white/60">ShortSage staff area. This is not the admin sign-in.</p>
        {step === 'login' && (
          <div className="mt-4 flex flex-col gap-3">
            <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Work email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
            <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') submitLogin(); }} />
            <button onClick={submitLogin} disabled={busy || !email || !password} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold disabled:opacity-50">Sign in</button>
            <p className="text-xs text-white/50">Staff accounts are created by invitation only. The invite link takes you to the register page.</p>
          </div>
        )}
        {step === 'setup' && (
          <div className="mt-4 flex flex-col gap-3">
            <p className="text-sm text-white/70">Set up two-factor authentication. Add this secret to your authenticator app, then enter the 6-digit code it shows.</p>
            <p className="break-all rounded-lg bg-[var(--ss-canvas)] px-3 py-2 font-mono text-sm">{secret}</p>
            <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="6-digit code" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} />
            <button onClick={submitSetup} disabled={busy || code.length !== 6} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold disabled:opacity-50">Enable and sign in</button>
          </div>
        )}
        {step === 'code' && (
          <div className="mt-4 flex flex-col gap-3">
            <p className="text-sm text-white/70">Enter the 6-digit code from your authenticator app.</p>
            <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="6-digit code" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') submitCode(); }} />
            <button onClick={submitCode} disabled={busy || code.length !== 6} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold disabled:opacity-50">Sign in</button>
          </div>
        )}
        {step === 'email-verify' && (
          <div className="mt-4 flex flex-col gap-3">
            <button onClick={requestEmailCode} disabled={busy} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold disabled:opacity-50">Send me a code</button>
            <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="6-digit email code" inputMode="numeric" value={verifyCode} onChange={(e) => setVerifyCode(e.target.value)} />
            <button onClick={confirmEmailCode} disabled={busy || verifyCode.length !== 6} className="rounded-lg border border-[#23252c] px-3 py-2 text-sm font-semibold disabled:opacity-50">Verify email</button>
            <button onClick={() => setStep('login')} className="text-sm text-white/60">Back to sign-in</button>
          </div>
        )}
        {error && <p className="mt-3 text-sm text-red-400">{error}</p>}
        {message && <p className="mt-3 text-sm text-green-400">{message}</p>}
      </div>
    </div>
  );
}

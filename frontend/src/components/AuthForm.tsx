'use client';
import { useEffect, useState } from 'react';
import { Turnstile } from '@marsidev/react-turnstile';
import { authErrorMessage, authRequest, COUNTRY_OPTIONS, fetchAuthMethods, fetchGeoCountry, fetchPublicReferralInfo, fetchTurnstileSiteKey, setUserCountry, type PublicReferralInfo } from '@/lib/api';
import { savePendingCountry, saveSession, takePendingCountry } from '@/lib/auth';
import PasswordStrengthMeter, { passwordIsStrong } from './PasswordStrengthMeter';

export default function AuthForm({ mode }: { mode: 'login' | 'register' }) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [country, setCountry] = useState('IN');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  // Part 6: a banned login (403 with the banned wording) gets its own
  // panel — the ban reason + support contact — instead of the generic
  // red error line.
  const [banned, setBanned] = useState('');
  const [busy, setBusy] = useState(false);
  const [needsVerification, setNeedsVerification] = useState(false);
  const [resendMsg, setResendMsg] = useState('');
  const [refCode, setRefCode] = useState('');
  const [refInfo, setRefInfo] = useState<PublicReferralInfo | null>(null);
  const [nextPath, setNextPath] = useState('/dashboard');
  // 4-digit recovery PIN (MPIN): shown at register while the PIN
  // system is enabled (admin toggle). Defaults to ON until the
  // server says otherwise.
  const [pin, setPin] = useState('');
  const [pinEnabled, setPinEnabled] = useState(true);
  const [googleLoginEnabled, setGoogleLoginEnabled] = useState(false);
  // Terms agreement (register only): a required checkbox — the
  // backend refuses registration without it and records the tick.
  const [agreed, setAgreed] = useState(false);
  // Cloudflare Turnstile bot check: undefined = site key still
  // loading, null = not configured (no widget, no check), a string =
  // configured (widget renders, token required to submit). The
  // server is the authority — it verifies the token and answers
  // 422 when the check is missing or fails.
  const [turnstileSiteKey, setTurnstileSiteKey] = useState<string | null | undefined>(undefined);
  const [turnstileToken, setTurnstileToken] = useState('');
  const [turnstileNonce, setTurnstileNonce] = useState(0);
  const turnstileRequired = typeof turnstileSiteKey === 'string' && turnstileSiteKey.length > 0;

  // Referral link (?ref=CODE) — read client-side so the page stays
  // statically renderable (no useSearchParams / Suspense needed).
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const code = params.get('ref') ?? '';
    if (code.trim()) {
      setRefCode(code.trim().toUpperCase());
      // Live reward numbers for the banner (never hardcoded).
      fetchPublicReferralInfo().then(setRefInfo).catch(() => {});
    }
    // After login, go back where the user was headed (?next=/dashboard/…).
    // Same-site paths only — anything else falls back to /dashboard.
    const next = params.get('next') ?? '';
    if (next.startsWith('/') && !next.startsWith('//')) setNextPath(next);
  }, []);

  // Country: pre-fill from the IP country (Cloudflare) when available.
  // The user picks it ONCE at signup — after it is saved it is locked.
  useEffect(() => {
    fetchTurnstileSiteKey().then(setTurnstileSiteKey).catch(() => setTurnstileSiteKey(null));
    (async () => {
      try {
        const methods = await fetchAuthMethods();
        setPinEnabled(methods.pin_enabled);
        setGoogleLoginEnabled(methods.google_login_enabled);
      } catch { /* PIN field stays visible on the ON default; Google button stays hidden */ }
    })();
    if (mode !== 'register') return;
    (async () => {
      try {
        const geo = await fetchGeoCountry();
        const detected = geo.country ?? geo.default_suggestion ?? 'IN';
        if (COUNTRY_OPTIONS.some((c) => c.code === detected)) setCountry(detected);
      } catch { /* keep the IN default when geo lookup fails */ }
    })();
  }, [mode]);

  const pinValid = /^\d{4}$/.test(pin) && pin !== '0000';

  function validate(): string {
    if (mode === 'register' && name.trim().length < 2) return 'Please enter your name.';
    if (!/.+@.+\..+/.test(email)) return 'Please enter a valid email address.';
    if (mode === 'register') {
      if (password.length < 8) return 'Password must be at least 8 characters.';
      if (!passwordIsStrong(password, email)) return 'Password is not strong enough — check the list below: capital letter, small letter, number and special character are all required.';
      if (pinEnabled && !pinValid) return 'Create a 4-digit recovery PIN (not 0000). You will need it to reset your password if you forget it.';
      if (!agreed) return 'Please agree to the Terms of Service and Privacy Policy to create an account.';
    } else if (password.length < 8) return 'Password must be at least 8 characters.';
    if (turnstileRequired && !turnstileToken) return 'Please complete the security check below before continuing.';
    return '';
  }

  const registerReady = mode === 'login' || (passwordIsStrong(password, email) && name.trim().length >= 2 && /.+@.+\..+/.test(email) && (!pinEnabled || pinValid) && agreed);

  /** Country picked at signup, saved with the session's token.
   *  Called right after a successful sign-in (a token exists by
   *  then). At register time with email confirmation pending there
   *  is no token yet — the pick is stored and applied on first login. */
  async function applyPendingCountry(): Promise<void> {
    const picked = takePendingCountry();
    if (!picked) return;
    try { await setUserCountry(picked); } catch { /* locked/already set — Settings shows the saved value */ }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const v = validate();
    if (v) { setError(v); setMessage(''); return; }
    setBusy(true); setError(''); setMessage(''); setBanned('');
    const path = mode === 'login' ? '/api/auth/login' : '/api/auth/register';
    const body = mode === 'login' ? { email, password } : { name, email, password, agreed_to_terms: true, ...(pinEnabled ? { pin } : {}), ...(refCode ? { referral_code: refCode } : {}) };
    if (turnstileToken) (body as Record<string, unknown>).turnstile_token = turnstileToken;
    let res;
    try {
      res = await authRequest(path, body);
    } catch {
      // A network/CORS failure must never leave the button stuck on
      // "Please wait…" — show a plain message instead.
      setError('Could not reach the server. Check your connection and try again.');
      setBusy(false);
      return;
    }
    setBusy(false);
    if (!res.ok) {
      // A banned account gets the dedicated banned panel (reason +
      // support contact from the server); everything else keeps the
      // plain error line. Any other page that hits a banned 403 shows
      // the same server wording through its own error handling.
      if (res.status === 403 && res.detail.startsWith('Your account has been banned')) {
        setBanned(res.detail);
      } else {
        setError(authErrorMessage(res));
      }
      // A Turnstile token is single-use: after a failed submit the
      // widget must produce a fresh one, so remount it.
      if (turnstileRequired) { setTurnstileToken(''); setTurnstileNonce((n) => n + 1); }
      return;
    }
    // A session (access + refresh token) means the user is signed in:
    // store it and go to the dashboard. No token means email
    // confirmation is still pending — show the verification screen.
    const session = saveSession(res.data);
    if (session) {
      await applyPendingCountry();
      // A referral note (applied, paid, or rejected) is already
      // inside res.detail — the server applies the code at signup.
      setMessage(res.detail);
      window.location.href = nextPath;
      return;
    }
    setMessage(res.detail);
    if (mode === 'register') {
      setNeedsVerification(true);
      // No session yet (email confirmation pending): remember the
      // country pick so the first login after verification saves it.
      savePendingCountry(country);
    }
  }

  async function resendVerification() {
    setBusy(true); setResendMsg('');
    const res = await authRequest('/api/auth/send-verification', { email });
    setBusy(false);
    setResendMsg(res.ok ? res.detail : authErrorMessage(res));
  }

  if (needsVerification) {
    return (
      <div className="card animate-fade-up mx-auto w-full max-w-md p-6 md:p-8" role="status">
        <h2 className="text-xl font-bold">Check your email to verify</h2>
        <p className="mt-2 text-sm text-gray-300">We sent a verification link to <strong>{email}</strong>. It is valid for 24 hours. Open the link to verify your account, then log in.</p>
        <p className="mt-2 text-xs text-gray-500">Didn&apos;t get it? Check your spam folder, or resend the email below.</p>
        <button className="btn-primary mt-4 w-full justify-center" onClick={resendVerification} disabled={busy}>{busy ? 'Sending…' : 'Resend verification email'}</button>
        {resendMsg && <p className="mt-3 text-sm text-gray-300">{resendMsg}</p>}
        {message && <p className="mt-3 text-sm text-green-300">{message}</p>}
      </div>
    );
  }

  async function google() {
    setBusy(true); setError(''); setMessage(''); setBanned('');
    const res = await authRequest('/api/auth/google', {});
    setBusy(false);
    if (res.ok) setMessage(res.detail);
    else if (res.status === 403 && res.detail.startsWith('Your account has been banned')) setBanned(res.detail);
    else setError(authErrorMessage(res));
  }

  return (
    <div className="card animate-fade-up mx-auto w-full max-w-md p-6 md:p-8">
      {googleLoginEnabled && (
        <>
          <button type="button" onClick={google} disabled={busy} className="btn-ghost w-full justify-center !rounded-xl">
            <span aria-hidden="true">G</span> Continue with Google
          </button>
          <div className="my-5 flex items-center gap-3 text-xs text-gray-500"><span className="h-px flex-1 bg-[#33334a]" />or with email<span className="h-px flex-1 bg-[#33334a]" /></div>
        </>
      )}
      {mode === 'register' && refCode && (
        <p className="mb-4 rounded-lg border border-violet-500/40 bg-violet-500/10 p-3 text-sm text-violet-200">
          Referred by code <strong>{refCode}</strong> — {refInfo
            ? <>you will earn {refInfo.referee_reward_credits} credits + {refInfo.referee_reward_minutes} minutes once your email is confirmed, and your referrer earns {refInfo.referrer_reward_credits} credits + {refInfo.referrer_reward_minutes} minutes.</>
            : <>you and your referrer both earn bonus credits and minutes once your email is confirmed.</>}
        </p>
      )}
      <form onSubmit={submit} className="space-y-4" noValidate>
        {mode === 'register' && (
          <div><label className="label" htmlFor="auth-name">Full name</label><input id="auth-name" className="input" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} /></div>
        )}
        <div><label className="label" htmlFor="auth-email">Email</label><input id="auth-email" type="email" className="input" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} /></div>
        <div><label className="label" htmlFor="auth-password">Password</label><input id="auth-password" type="password" className="input" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} value={password} onChange={(e) => setPassword(e.target.value)} />
        {mode === 'register'
          ? <PasswordStrengthMeter password={password} identity={email} />
          : <p className="mt-1 text-xs text-gray-500">At least 8 characters.</p>}
        </div>
        {mode === 'login' && (
          <p className="text-right text-xs"><a className="text-violet-300 underline" href="/forgot-password">Forgot password?</a></p>
        )}
        {mode === 'register' && pinEnabled && (
          <div>
            <label className="label" htmlFor="auth-pin">4-digit recovery PIN (like an MPIN)</label>
            <input id="auth-pin" type="password" className="input tracking-[0.4em] text-center text-xl" inputMode="numeric" maxLength={4} autoComplete="off" value={pin} onChange={(e) => setPin(e.target.value.replace(/\D/g, ''))} placeholder="••••" />
            <p className="mt-1 text-xs text-gray-500">You will need this PIN to reset your password if you forget it — even when email is off. 5 wrong tries lock it for 10 minutes. Don&apos;t use 0000.</p>
          </div>
        )}
        {mode === 'register' && (
          <div>
            <label className="label" htmlFor="auth-country">Country — set once, then locked</label>
            <select id="auth-country" className="input" value={country} onChange={(e) => setCountry(e.target.value)}>
              {COUNTRY_OPTIONS.map((c) => (<option key={c.code} value={c.code}>{c.name} ({c.code}) — {c.code === 'IN' ? 'INR' : 'USD'}</option>))}
            </select>
            <p className="mt-1 text-xs text-gray-500">India pays in ₹ (INR), other countries in $ (USD). Your country cannot be changed after signup — only an admin can change it. Choose carefully.</p>
          </div>
        )}
        {banned && (
          <div role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-4">
            <p className="font-semibold text-red-200">Your account has been banned</p>
            <p className="mt-2 text-sm text-red-300">{banned}</p>
            <p className="mt-3 text-sm text-gray-300">
              If you think this is a mistake, <a className="text-violet-300 underline" href="/contact">contact customer support</a>.
            </p>
          </div>
        )}
        {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
        {mode === 'register' && (
          <label className="flex items-start gap-2 text-left text-sm text-gray-300" htmlFor="auth-agree">
            <input id="auth-agree" type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-violet-500" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
            <span>I agree to the <a href="/terms" target="_blank" rel="noopener noreferrer" className="text-violet-300 underline">Terms of Service</a> and <a href="/privacy" target="_blank" rel="noopener noreferrer" className="text-violet-300 underline">Privacy Policy</a> — including that ShortSage never sells my data, and that connecting a social account is only used to upload the clips I choose.</span>
          </label>
        )}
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
        <button className="btn-primary w-full justify-center" type="submit" disabled={busy || !registerReady || (turnstileRequired && !turnstileToken)}>{busy ? 'Please wait…' : mode === 'login' ? 'Log in' : 'Create free account'}</button>
        {turnstileRequired && !turnstileToken && (
          <p className="text-center text-xs text-gray-500">Complete the security check above to continue.</p>
        )}
        {mode === 'register' && !registerReady && password.length > 0 && (
          <p className="text-center text-xs text-gray-500">Complete the password checklist above to continue.</p>
        )}
      </form>
    </div>
  );
}

'use client';
import { useEffect, useState } from 'react';
import { Turnstile } from '@marsidev/react-turnstile';
import { authErrorMessage, authRequest, COUNTRY_OPTIONS, fetchAuthMethods, fetchFlags, fetchGeoCountry, fetchPublicReferralInfo, fetchTurnstileSiteKey, requestDeviceUnbind, sendPhoneOtp, setUserCountry, verifyPhoneOtp, type PublicReferralInfo } from '@/lib/api';
import { savePendingCountry, saveSession, takePendingCountry } from '@/lib/auth';
import { getDeviceFingerprint } from '@/lib/fingerprint';
import PasswordStrengthMeter, { passwordIsStrong } from './PasswordStrengthMeter';

/** Friendly "try again in…" text from the lock retry seconds the
 *  server sends (retry_after_seconds on a locked login). */
function retryAfterText(seconds: number | null): string {
  if (seconds == null || seconds <= 0) return 'Try again later.';
  if (seconds < 60) return `Try again in ${seconds} second${seconds === 1 ? '' : 's'}.`;
  const mins = Math.ceil(seconds / 60);
  return `Try again in about ${mins} minute${mins === 1 ? '' : 's'}.`;
}

export default function AuthForm({ mode }: { mode: 'login' | 'register' }) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [country, setCountry] = useState('IN');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  // Part 6: a banned/suspended login (403 with the server wording)
  // gets its own panel — the server message is shown verbatim,
  // instead of the generic red error line.
  const [banned, setBanned] = useState('');
  // Anti-cheat redesign (2026-11-27): after 3 failed logins the
  // server asks for a human check (human_check_required), and after
  // 5 it locks logins for a while (locked + retry_after_seconds).
  // Both ride in the 400 detail object — never a ban, only a lock.
  const [humanCheckRequired, setHumanCheckRequired] = useState(false);
  // Device notice: this device is already linked to another
  // account. Never a penalty and never a block — the sign-in still
  // succeeds, and the user can ask the admin to unbind the device.
  const [deviceNotice, setDeviceNotice] = useState<{ message: string; device_id: string } | null>(null);
  const [unbindMsg, setUnbindMsg] = useState('');
  const [unbindBusy, setUnbindBusy] = useState(false);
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
  // Phone verification (register only): gated by the public
  // `phone_verification` flag (GET /api/flags, default OFF). When
  // OFF the form below is exactly today's signup — no phone step.
  // When ON, signup becomes details → phone number → 6-digit OTP,
  // and the account is created only after the code verifies.
  const [phoneVerificationOn, setPhoneVerificationOn] = useState(false);
  const [phoneStep, setPhoneStep] = useState<'details' | 'phone' | 'otp'>('details');
  const [phone, setPhone] = useState('');
  const [otp, setOtp] = useState('');
  const [phoneVerified, setPhoneVerified] = useState(false);
  const [otpError, setOtpError] = useState('');
  const [otpMsg, setOtpMsg] = useState('');
  const [otpBusy, setOtpBusy] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);
  // Device fingerprint (SHA-256 hash only — see lib/fingerprint.ts).
  // null = fingerprinting failed; the request then simply carries no
  // fingerprint and signup/login continue as before.
  const [fingerprint, setFingerprint] = useState<string | null>(null);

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

  // Phone verification flag + device fingerprint. Both fail soft:
  // a flag fetch failure means OFF (today's signup, no phone step);
  // a fingerprint failure means no fingerprint is sent.
  useEffect(() => {
    getDeviceFingerprint().then(setFingerprint).catch(() => setFingerprint(null));
    if (mode !== 'register') return;
    fetchFlags().then((flags) => setPhoneVerificationOn(flags.phone_verification === true)).catch(() => setPhoneVerificationOn(false));
  }, [mode]);

  // Resend-code cooldown countdown.
  useEffect(() => {
    if (resendCooldown <= 0) return;
    const t = setTimeout(() => setResendCooldown((n) => n - 1), 1000);
    return () => clearTimeout(t);
  }, [resendCooldown]);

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

  /** Phone verification steps (register, flag ON only). The phone
   *  number is normalised (spaces/dashes stripped) before sending.
   *  Server messages are shown verbatim — including rate-limit
   *  ("try again in…") and wrong/expired-code errors. */
  const cleanPhone = phone.replace(/[\s-]/g, '');
  const phoneValid = /^\+?[1-9]\d{6,14}$/.test(cleanPhone);
  const otpValid = /^\d{6}$/.test(otp);

  async function sendCode(): Promise<void> {
    setOtpBusy(true); setOtpError(''); setOtpMsg('');
    try {
      const r = await sendPhoneOtp(cleanPhone);
      setOtpMsg(r.detail || 'Code sent. Check your phone.');
      setPhoneStep('otp');
      setResendCooldown(30);
    } catch (e) {
      setOtpError(e instanceof Error ? e.message : 'Could not send the code.');
    }
    setOtpBusy(false);
  }

  async function verifyAndRegister(): Promise<void> {
    if (!otpValid) { setOtpError('Enter the 6-digit code we sent you.'); return; }
    setOtpBusy(true); setOtpError(''); setOtpMsg('');
    try {
      const r = await verifyPhoneOtp(cleanPhone, otp);
      if (!r.verified) {
        setOtpError('That code did not work. Check it and try again.');
        setOtpBusy(false);
        return;
      }
      setPhoneVerified(true);
      setOtpBusy(false);
      await doAuthSubmit();
    } catch (e) {
      setOtpError(e instanceof Error ? e.message : 'Could not verify the code.');
      setOtpBusy(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    // Phone verification ON: walk details → phone → OTP, and only
    // create the account after the code verifies. Flag OFF (or
    // login): straight to the unchanged auth submit below.
    if (mode === 'register' && phoneVerificationOn && !phoneVerified) {
      if (phoneStep === 'details') {
        const v = validate();
        if (v) { setError(v); setMessage(''); return; }
        setError('');
        setPhoneStep('phone');
        return;
      }
      if (phoneStep === 'phone') {
        if (!phoneValid) { setOtpError('Enter a valid phone number, with country code (e.g. +919999999999).'); return; }
        await sendCode();
        return;
      }
      await verifyAndRegister();
      return;
    }
    await doAuthSubmit();
  }

  async function doAuthSubmit() {
    const v = validate();
    if (v) {
      setError(v); setMessage('');
      // Phone flow: a late validation failure (e.g. the Turnstile
      // token expired while the user typed the OTP) must show the
      // details again, where the security check lives — the widget
      // is hidden on the phone/OTP steps.
      if (mode === 'register' && phoneVerified) setPhoneStep('details');
      return;
    }
    setBusy(true); setError(''); setMessage(''); setBanned('');
    const path = mode === 'login' ? '/api/auth/login' : '/api/auth/register';
    // Both identity signals go with every register/login: the
    // device fingerprint hash (when collection succeeded) AND the
    // localStorage device id (X-Device-Id header, added by
    // authRequest). The verified phone rides along on register so
    // the server can attach it to the new account.
    const fp = fingerprint ? { device_fingerprint: fingerprint } : {};
    const body = mode === 'login'
      ? { email, password, ...fp }
      : { name, email, password, agreed_to_terms: true, ...(pinEnabled ? { pin } : {}), ...(refCode ? { referral_code: refCode } : {}), ...(phoneVerified ? { phone: cleanPhone } : {}), ...fp };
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
      // A banned or suspended account gets the dedicated panel with
      // the server message shown verbatim; an actor block (429)
      // shows its server message verbatim too. A wrong password /
      // unknown email (400, object detail) is identical either way:
      // a human check after 3 failures, a lock after 5 — with the
      // retry time. Any other page that hits a 403 shows the same
      // server wording through its own error handling.
      const detailObj = res.detailObj ?? null;
      if (res.status === 403 && (res.detail.startsWith('Your account is banned') || res.detail.startsWith('Your account is suspended'))) {
        setBanned(res.detail);
      } else if (res.status === 429) {
        setError(res.detail || authErrorMessage(res));
      } else if (detailObj) {
        if (detailObj.human_check_required) {
          setHumanCheckRequired(true);
          setError(`${detailObj.message} Please complete the security check below and try again.`);
        } else if (detailObj.locked) {
          setError(`${detailObj.message} ${retryAfterText(detailObj.retry_after_seconds)}`);
        } else {
          setError(detailObj.message);
        }
      } else {
        setError(authErrorMessage(res));
      }
      // A Turnstile token is single-use: after a failed submit the
      // widget must produce a fresh one, so remount it.
      if (turnstileRequired) { setTurnstileToken(''); setTurnstileNonce((n) => n + 1); }
      // Phone flow: show the details again so the user can fix
      // them (the phone stays verified — no second OTP needed).
      if (mode === 'register' && phoneVerified) setPhoneStep('details');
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
      // Device notice: this device is already linked to another
      // account. The sign-in still worked — show the notice with a
      // "Request unbind" button instead of redirecting straight away.
      const notice = (res.data as { device_notice?: { message: string; device_id: string } } | null)?.device_notice;
      if (notice && notice.device_id) {
        setDeviceNotice(notice);
        return;
      }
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

  async function requestUnbind() {
    if (!deviceNotice) return;
    setUnbindBusy(true); setUnbindMsg('');
    try {
      const detail = await requestDeviceUnbind(deviceNotice.device_id);
      setUnbindMsg(detail || 'Unbind request sent to the admin.');
    } catch (e) {
      setUnbindMsg(e instanceof Error ? e.message : 'Could not send the request.');
    }
    setUnbindBusy(false);
  }

  // Device notice (sign-in succeeded, but this device is already
  // linked to another account): show the server notice, offer the
  // unbind request, and let the user continue to the dashboard.
  if (deviceNotice) {
    return (
      <div className="card animate-fade-up mx-auto w-full max-w-md p-6 md:p-8" role="status">
        <h2 className="text-xl font-bold">Signed in — one thing about this device</h2>
        <p className="mt-2 text-sm text-gray-300">{deviceNotice.message}</p>
        <button className="btn-primary mt-4 w-full justify-center" onClick={requestUnbind} disabled={unbindBusy}>{unbindBusy ? 'Sending…' : 'Request unbind'}</button>
        {unbindMsg && <p className="mt-3 text-sm text-gray-300">{unbindMsg}</p>}
        <button className="btn-ghost mt-3 w-full justify-center" onClick={() => { window.location.href = nextPath; }}>Continue to dashboard</button>
      </div>
    );
  }

  async function google() {
    setBusy(true); setError(''); setMessage(''); setBanned('');
    const res = await authRequest('/api/auth/google', fingerprint ? { device_fingerprint: fingerprint } : {});
    setBusy(false);
    if (res.ok) setMessage(res.detail);
    else if (res.status === 403 && (res.detail.startsWith('Your account is banned') || res.detail.startsWith('Your account is suspended'))) setBanned(res.detail);
    else setError(authErrorMessage(res));
  }

  // Which step's fields show. Flag OFF (or login): always the
  // details — the form is byte-for-byte today's form. Flag ON:
  // details first, then phone, then OTP.
  const showDetails = mode === 'login' || !phoneVerificationOn || phoneStep === 'details';
  const submitLabel = busy || otpBusy
    ? 'Please wait…'
    : mode === 'login'
      ? 'Log in'
      : phoneVerificationOn && !phoneVerified
        ? phoneStep === 'details' ? 'Continue' : phoneStep === 'phone' ? 'Send code' : 'Verify & create account'
        : 'Create free account';
  const submitDisabled = busy || otpBusy || (mode === 'register' && phoneVerificationOn && !phoneVerified
    ? phoneStep === 'details'
      ? !registerReady || (turnstileRequired && !turnstileToken)
      : phoneStep === 'phone' ? !phoneValid : !otpValid
    : mode === 'register'
      ? !registerReady || (turnstileRequired && !turnstileToken)
      : false);

  return (
    <div className="card animate-fade-up mx-auto w-full max-w-md p-6 md:p-8">
      {googleLoginEnabled && (
        <>
          <button type="button" onClick={google} disabled={busy} className="btn-ghost w-full justify-center !rounded-xl">
            <span aria-hidden="true">G</span> Continue with Google
          </button>
          <div className="my-5 flex items-center gap-3 text-xs text-gray-500"><span className="h-px flex-1 bg-[var(--ss-line-strong)]" />or with email<span className="h-px flex-1 bg-[var(--ss-line-strong)]" /></div>
        </>
      )}
      {mode === 'register' && refCode && (
        <p className="mb-4 rounded-lg border border-brand bg-brand-soft p-3 text-sm text-brand">
          Referred by code <strong>{refCode}</strong> — {refInfo
            ? <>you will earn {refInfo.referee_reward_credits} credits + {refInfo.referee_reward_minutes} minutes once your email is confirmed, and your referrer earns {refInfo.referrer_reward_credits} credits + {refInfo.referrer_reward_minutes} minutes.</>
            : <>you and your referrer both earn bonus credits and minutes once your email is confirmed.</>}
        </p>
      )}
      <form onSubmit={submit} className="space-y-4" noValidate>
        {mode === 'register' && showDetails && (
          <div><label className="label" htmlFor="auth-name">Full name</label><input id="auth-name" className="input" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} /></div>
        )}
        {showDetails && (
          <div><label className="label" htmlFor="auth-email">Email</label><input id="auth-email" type="email" className="input" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} /></div>
        )}
        {showDetails && (
          <div><label className="label" htmlFor="auth-password">Password</label><input id="auth-password" type="password" className="input" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} value={password} onChange={(e) => setPassword(e.target.value)} />
          {mode === 'register'
            ? <PasswordStrengthMeter password={password} identity={email} />
            : <p className="mt-1 text-xs text-gray-500">At least 8 characters.</p>}
          </div>
        )}
        {mode === 'login' && (
          <p className="text-right text-xs"><a className="text-brand underline" href="/forgot-password">Forgot password?</a></p>
        )}
        {mode === 'register' && pinEnabled && showDetails && (
          <div>
            <label className="label" htmlFor="auth-pin">4-digit recovery PIN (like an MPIN)</label>
            <input id="auth-pin" type="password" className="input tracking-[0.4em] text-center text-xl" inputMode="numeric" maxLength={4} autoComplete="off" value={pin} onChange={(e) => setPin(e.target.value.replace(/\D/g, ''))} placeholder="••••" />
            <p className="mt-1 text-xs text-gray-500">You will need this PIN to reset your password if you forget it — even when email is off. 5 wrong tries lock it for 10 minutes. Don&apos;t use 0000.</p>
          </div>
        )}
        {mode === 'register' && showDetails && (
          <div>
            <label className="label" htmlFor="auth-country">Country — set once, then locked</label>
            <select id="auth-country" className="input" value={country} onChange={(e) => setCountry(e.target.value)}>
              {COUNTRY_OPTIONS.map((c) => (<option key={c.code} value={c.code}>{c.name} ({c.code}) — {c.code === 'IN' ? 'INR' : 'USD'}</option>))}
            </select>
            <p className="mt-1 text-xs text-gray-500">India pays in ₹ (INR), other countries in $ (USD). Your country cannot be changed after signup — only an admin can change it. Choose carefully.</p>
          </div>
        )}
        {/* Phone verification — register only, and ONLY while the
            phone_verification flag is ON. Flag OFF: this never
            renders and signup is exactly today's flow. */}
        {mode === 'register' && phoneVerificationOn && phoneStep === 'phone' && (
          <div>
            <h2 className="text-lg font-bold">Verify your phone number</h2>
            <p className="mt-1 text-sm text-gray-400">We&apos;ll text a 6-digit code to this number to confirm it&apos;s yours.</p>
            <label className="label mt-4" htmlFor="auth-phone">Phone number</label>
            <input id="auth-phone" type="tel" className="input" autoComplete="tel" placeholder="+919999999999" value={phone} onChange={(e) => setPhone(e.target.value)} />
            <p className="mt-1 text-xs text-gray-500">Include your country code (e.g. +91 for India). Standard SMS charges may apply.</p>
            <button type="button" className="mt-3 text-sm text-brand underline" onClick={() => { setPhoneStep('details'); setOtpError(''); }}>← Back to your details</button>
          </div>
        )}
        {mode === 'register' && phoneVerificationOn && phoneStep === 'otp' && (
          <div>
            <h2 className="text-lg font-bold">Enter the 6-digit code</h2>
            <p className="mt-1 text-sm text-gray-400">We sent a code to <strong>{phone}</strong>. It expires in a few minutes.</p>
            <label className="label mt-4" htmlFor="auth-otp">6-digit code</label>
            <input id="auth-otp" className="input tracking-[0.4em] text-center text-xl" inputMode="numeric" maxLength={6} autoComplete="one-time-code" value={otp} onChange={(e) => setOtp(e.target.value.replace(/\D/g, ''))} placeholder="••••••" />
            <div className="mt-3 flex items-center justify-between text-sm">
              <button type="button" className="text-brand underline" onClick={() => { setPhoneStep('phone'); setOtp(''); setOtpError(''); setOtpMsg(''); }}>Use a different number</button>
              <button type="button" className="text-brand underline disabled:text-gray-500 disabled:no-underline" onClick={sendCode} disabled={otpBusy || resendCooldown > 0}>{resendCooldown > 0 ? `Resend code in ${resendCooldown}s` : 'Resend code'}</button>
            </div>
          </div>
        )}
        {otpError && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{otpError}</p>}
        {otpMsg && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{otpMsg}</p>}
        {banned && (
          <div role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-4">
            <p className="text-sm text-red-300">{banned}</p>
            <p className="mt-3 text-sm text-gray-300">
              If you think this is a mistake, <a className="text-brand underline" href="/contact">contact customer support</a>.
            </p>
          </div>
        )}
        {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
        {mode === 'register' && showDetails && (
          <label className="flex items-start gap-2 text-left text-sm text-gray-300" htmlFor="auth-agree">
            <input id="auth-agree" type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-[var(--ss-accent)]" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
            <span>I agree to the <a href="/terms" target="_blank" rel="noopener noreferrer" className="text-brand underline">Terms of Service</a> and <a href="/privacy" target="_blank" rel="noopener noreferrer" className="text-brand underline">Privacy Policy</a> — including that ShortSage never sells my data, and that connecting a social account is only used to upload the clips I choose.</span>
          </label>
        )}
        {humanCheckRequired && !turnstileRequired && showDetails && (
          <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">The server asked for a security check, but none is set up right now. Try again in a little while.</p>
        )}
        {turnstileRequired && showDetails && (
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
        <button className="btn-primary w-full justify-center" type="submit" disabled={submitDisabled}>{submitLabel}</button>
        {turnstileRequired && showDetails && !turnstileToken && (
          <p className="text-center text-xs text-gray-500">Complete the security check above to continue.</p>
        )}
        {mode === 'register' && showDetails && !registerReady && password.length > 0 && (
          <p className="text-center text-xs text-gray-500">Complete the password checklist above to continue.</p>
        )}
      </form>
    </div>
  );
}

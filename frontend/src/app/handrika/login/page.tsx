'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { Eye, EyeOff } from 'lucide-react';
import { adminLogin, getAdminSession, setAdminSession, clearAdminSession } from '@/lib/api';

export default function AdminLogin() {
  const router = useRouter();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [signedIn, setSignedIn] = useState('');

  useEffect(() => {
    const session = getAdminSession();
    if (session) setSignedIn(session.email);
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError('');
    try {
      const session = await adminLogin(email.trim(), password);
      setAdminSession(session.token, session.email);
      router.replace('/handrika');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Admin login failed.');
    }
    setBusy(false);
  }

  function logOut() {
    clearAdminSession();
    setSignedIn('');
    setEmail('');
    setPassword('');
  }

  return (
    <div className="admin-theme relative flex min-h-screen items-center justify-center overflow-hidden bg-[#090A0F] px-4 py-10">
      {/* Stitch ambient violet glows. */}
      <div aria-hidden="true" className="pointer-events-none absolute -left-32 top-1/4 h-96 w-96 rounded-full bg-[#7C3AED]/20 blur-3xl" />
      <div aria-hidden="true" className="pointer-events-none absolute -right-24 bottom-1/4 h-80 w-80 rounded-full bg-[#7C3AED]/15 blur-3xl" />
      <div className="relative w-full max-w-md">
        <div className="text-center">
          <img src="/logo-lockup.png" alt="ShortSage" width={180} height={180} className="mx-auto w-44" />
          <p className="mt-6 inline-flex items-center gap-2 rounded-full border border-[#7C3AED]/40 bg-[#7C3AED]/20 px-3 py-1 text-xs font-semibold uppercase tracking-wide text-[#A78BFA]">
            <span aria-hidden="true" className="h-1.5 w-1.5 animate-pulse rounded-full bg-[#A78BFA]" />
            Admin area
          </p>
          <h1 className="mt-4 text-3xl font-bold tracking-tight text-[#F8FAFC]">Admin sign-in</h1>
          <p className="mt-2 text-sm text-[#94A3B8]">This is the separate admin login — not the user sign-in. Only the admin email and password work here.</p>
        </div>

        {signedIn ? (
          <div className="card mt-8 p-5 text-center">
            <p className="text-sm text-gray-300">Signed in as <strong>{signedIn}</strong>.</p>
            <div className="mt-5 flex justify-center gap-3">
              <button className="btn-primary" onClick={() => router.push('/handrika')}>Go to admin</button>
              <button className="btn-ghost" onClick={logOut}>Log out</button>
            </div>
            <p className="mt-4 text-xs text-gray-500">Signing in stays in this browser tab only — closing the tab signs you out.</p>
          </div>
        ) : (
          <form className="card relative mt-8 space-y-4 overflow-hidden bg-[#1E1F25]/90 p-6 shadow-2xl backdrop-blur-xl" onSubmit={submit}>
            <div aria-hidden="true" className="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-[#A78BFA]/70 to-transparent" />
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
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1.5 text-[#94A3B8] hover:bg-[#181B26] hover:text-[#F8FAFC]"
                >
                  {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                </button>
              </div>
            </div>
            {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
            <button className="btn-primary w-full justify-center" type="submit" disabled={busy}>{busy ? 'Signing in…' : 'Sign in as admin'}</button>
            <p className="text-center text-xs text-gray-500">5 wrong tries lock admin logins for 10 minutes. The password is never shown anywhere after it is set.</p>
          </form>
        )}
        <p className="mt-6 text-center text-sm text-gray-500"><a href="/" className="text-[#A78BFA] underline">← Back to ShortSage</a></p>
      </div>
    </div>
  );
}

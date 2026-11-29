'use client';
import { Suspense, useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import Link from 'next/link';
import { authRequest } from '@/lib/api';

function VerifyEmailInner() {
  const params = useSearchParams();
  const token = params.get('token') ?? '';
  const [status, setStatus] = useState<'loading' | 'ok' | 'error'>('loading');
  const [detail, setDetail] = useState('');
  const [email, setEmail] = useState('');
  const [resendMsg, setResendMsg] = useState('');

  useEffect(() => {
    if (!token) { setStatus('error'); setDetail('Missing verification token. Use the link from your verification email.'); return; }
    (async () => {
      const r = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000'}/api/auth/verify-email?token=${encodeURIComponent(token)}`);
      const data = await r.json().catch(() => ({ detail: 'Unexpected response.' }));
      if (r.ok) { setStatus('ok'); setDetail(String(data.detail ?? 'Email verified.')); }
      else { setStatus('error'); setDetail(String(data.detail ?? 'Verification failed.')); }
    })();
  }, [token]);

  async function resend() {
    if (!email) { setResendMsg('Enter your email address first.'); return; }
    const res = await authRequest('/api/auth/send-verification', { email });
    setResendMsg(res.detail);
  }

  return (
    <>
      {status === 'loading' && <p className="mt-4 text-gray-400">Verifying your email…</p>}
      {status === 'ok' && (
        <div className="card mx-auto mt-6 max-w-md p-6">
          <p role="status" className="text-green-300">{detail}</p>
          <Link href="/login" className="btn-primary mt-4 justify-center">Log in</Link>
        </div>
      )}
      {status === 'error' && (
        <div className="card mx-auto mt-6 max-w-md p-6">
          <p role="alert" className="text-red-300">{detail}</p>
          <p className="mt-3 text-sm text-gray-400">Links are valid for 24 hours. Request a new verification email below.</p>
          <input className="input mt-4" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" aria-label="Email address" />
          <button className="btn-primary mt-3 w-full justify-center" onClick={resend}>Resend verification email</button>
          {resendMsg && <p className="mt-3 text-sm text-gray-300">{resendMsg}</p>}
        </div>
      )}
    </>
  );
}

export default function VerifyEmail() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 text-center">
      <h1 className="text-3xl font-bold">Email verification</h1>
      <Suspense fallback={<p className="mt-4 text-gray-400">Loading…</p>}>
        <VerifyEmailInner />
      </Suspense>
    </div>
  );
}

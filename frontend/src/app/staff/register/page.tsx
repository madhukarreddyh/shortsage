'use client';
import { useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { staffRegister } from '@/lib/api';

/** Staff register — only through an admin invite link
 *  (/staff/register?invite=<token>). After registering, the member
 *  sets up two-factor authentication, then signs in. */
export default function StaffRegister() {
  const router = useRouter();
  const params = useSearchParams();
  const invite = params.get('invite') ?? '';
  const [name, setName] = useState('');
  const [password, setPassword] = useState('');
  const [phone, setPhone] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit() {
    setBusy(true); setError('');
    try {
      await staffRegister(invite, name, password, phone);
      // Registered. The sign-in page runs the 2FA setup step
      // (login returns totp_setup_required on the first sign-in),
      // so go there instead of using the register token directly.
      router.replace('/staff/login');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Registration failed.');
    }
    setBusy(false);
  }

  if (!invite) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[var(--ss-canvas)] px-4 text-white">
        <div className="w-full max-w-sm rounded-xl border border-[#23252c] bg-[#15161b] p-6">
          <h1 className="text-xl font-semibold">Staff register</h1>
          <p className="mt-2 text-sm text-white/70">This page only works from the invite link the admin sent you. Staff accounts are created by invitation only.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--ss-canvas)] px-4 text-white">
      <div className="w-full max-w-sm rounded-xl border border-[#23252c] bg-[#15161b] p-6">
        <h1 className="text-xl font-semibold">Join as staff</h1>
        <p className="mt-1 text-sm text-white/60">Complete your registration, then sign in and set up two-factor authentication.</p>
        <div className="mt-4 flex flex-col gap-3">
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Your full name" value={name} onChange={(e) => setName(e.target.value)} />
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Phone (optional)" value={phone} onChange={(e) => setPhone(e.target.value)} />
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Choose a password (8+ characters)" type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
          <button onClick={submit} disabled={busy || !name || password.length < 8} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold disabled:opacity-50">Register</button>
        </div>
        {error && <p className="mt-3 text-sm text-red-400">{error}</p>}
      </div>
    </div>
  );
}

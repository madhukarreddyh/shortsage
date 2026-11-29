'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffMe, staffPresence, type StaffMember } from '@/lib/api';

/** Staff dashboard: who I am, my shift, my gates (agreement,
 *  verification, 2FA, email/phone), and the online toggle that
 *  marks me present for the live chat and the admin presence list. */
export default function StaffDashboard() {
  const [member, setMember] = useState<StaffMember | null>(null);
  const [error, setError] = useState('');
  const [onlineMsg, setOnlineMsg] = useState('');

  useEffect(() => {
    staffMe().then((d) => setMember(d.member)).catch((e) => setError(e instanceof Error ? e.message : 'Could not load.'));
  }, []);

  async function goOnline() {
    try {
      await staffPresence();
      setOnlineMsg('You are online now.');
      const d = await staffMe();
      setMember(d.member);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not mark online.');
    }
  }

  const g = member?.gates;
  const gates: { label: string; ok: boolean; note: string }[] = g ? [
    { label: 'Agreement', ok: g.agreement_accepted, note: g.agreement_accepted ? `Accepted (version ${g.agreement_version})` : 'Not accepted yet — open Agreement.' },
    { label: 'Verification (KYC)', ok: g.kyc_status === 'approved', note: g.kyc_status === 'approved' ? 'Approved' : g.kyc_status === 'pending' ? 'Your verification is under review.' : g.kyc_status === 'rejected' ? 'Your verification was rejected. Contact the admin.' : 'Not submitted yet — open Verification.' },
    { label: 'Two-factor authentication', ok: g.totp_enabled, note: g.totp_enabled ? 'Enabled' : 'Not enabled.' },
    { label: 'Email', ok: !g.email_verification_required || g.email_verified, note: g.email_verification_required ? (g.email_verified ? 'Verified' : 'Verification required.') : 'Not required.' },
    { label: 'Phone', ok: !g.phone_verification_required || g.phone_verified, note: g.phone_verification_required ? (g.phone_verified ? 'Verified' : 'Verification required.') : 'Not required.' },
  ] : [];

  return (
    <StaffShell active="dashboard">
      <h1 className="text-xl font-semibold">My dashboard</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {member && (
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
            <h2 className="font-semibold">{member.name}</h2>
            <p className="mt-1 text-sm text-white/60">{member.email}</p>
            <p className="mt-1 text-sm text-white/60">Role: {member.role_name}</p>
            <p className="mt-1 text-sm text-white/60">
              Shift: {member.shift ? `${member.shift_times.name} (${member.shift_times.start}–${member.shift_times.end}${member.shift_times.lunch_start ? `, lunch ${member.shift_times.lunch_start}–${member.shift_times.lunch_end}` : ''})` : 'Not set yet'}
            </p>
            <p className="mt-1 text-sm text-white/60">Status: {member.status} {member.online ? '(online now)' : '(offline)'}</p>
            <button onClick={goOnline} className="mt-3 rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold">Mark me online</button>
            {onlineMsg && <p className="mt-2 text-sm text-green-400">{onlineMsg}</p>}
          </div>
          <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
            <h2 className="font-semibold">Before you can work</h2>
            <ul className="mt-2 space-y-2">
              {gates.map((x) => (
                <li key={x.label} className="flex items-start gap-2 text-sm">
                  <span className={x.ok ? 'text-green-400' : 'text-yellow-400'}>{x.ok ? 'Done' : 'Waiting'}</span>
                  <span><b>{x.label}:</b> {x.note}</span>
                </li>
              ))}
            </ul>
            {!gates.every((x) => x.ok) && (
              <p className="mt-3 text-sm text-white/60">Your role features stay locked until every item above is done.</p>
            )}
          </div>
        </div>
      )}
    </StaffShell>
  );
}

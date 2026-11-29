'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminStaffMembers, adminStaffInvite, adminStaffResendInvite, adminStaffRevokeInvite,
  adminStaffSetRole, adminStaffSetShift, adminStaffDisable, adminStaffEnable,
  adminStaffFire, adminStaffRehire, adminStaffResetTotp, adminStaffRoles,
  type StaffMember, type StaffRole,
} from '@/lib/api';

/** Admin staff members: invite by email + role, see every member,
 *  change role/shift, disable, enable, fire (reason required),
 *  re-hire, reset 2FA. Staff can never reach this page — the
 *  server rejects staff tokens on every admin route. */
const SHIFTS = ['general', 'morning', 'evening', 'night'];

export default function AdminStaffMembers() {
  const [members, setMembers] = useState<StaffMember[]>([]);
  const [roles, setRoles] = useState<StaffRole[]>([]);
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteRole, setInviteRole] = useState('employee');
  const [inviteLink, setInviteLink] = useState('');
  const [fireReason, setFireReason] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const [m, r] = await Promise.all([adminStaffMembers(), adminStaffRoles()]);
      setMembers(m.members);
      setRoles(r.roles);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load staff.');
    }
  }

  useEffect(() => { load(); }, []);

  async function invite() {
    setError(''); setMessage(''); setInviteLink('');
    try {
      const d = await adminStaffInvite(inviteEmail, inviteRole);
      setInviteLink(d.invite_link);
      setMessage(`Invite created for ${inviteEmail}. Share this link with them:`);
      setInviteEmail('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not invite.');
    }
  }

  async function act(fn: () => Promise<unknown>, msg: string) {
    setError(''); setMessage('');
    try {
      await fn();
      setMessage(msg);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'That did not work.');
    }
  }

  return (
    <AdminShell active="staff" title="Staff members" description="Invite staff, set roles and shifts, disable or fire members.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      {inviteLink && <p className="mb-3 break-all rounded-lg border border-[#23252c] bg-[#15161b] p-3 text-sm">{inviteLink}</p>}
      <div className="mb-4 flex flex-wrap gap-2 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
        <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Staff email" type="email" value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)} />
        <select className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" value={inviteRole} onChange={(e) => setInviteRole(e.target.value)}>
          {roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
        </select>
        <button onClick={invite} disabled={!inviteEmail} className="rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Send invite</button>
      </div>
      <div className="space-y-2">
        {members.map((m) => (
          <div key={m.email} className="rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <b>{m.name}</b> <span className="text-white/60">({m.email})</span>
                <span className="ml-2">{m.status}</span>
                {m.online && <span className="ml-2 text-green-400">online</span>}
                <span className="ml-2 text-white/50">KYC: {m.kyc_status} — 2FA: {m.totp_enabled ? 'on' : 'off'}</span>
                {m.fired_reason && <span className="ml-2 text-red-400">Fired: {m.fired_reason}</span>}
              </div>
              <div className="flex flex-wrap gap-2">
                <select className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-2 py-1" value={m.role_id} onChange={(e) => act(() => adminStaffSetRole(m.email, e.target.value), `Role set for ${m.email}.`)}>
                  {roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                </select>
                <select className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-2 py-1" value={m.shift ?? ''} onChange={(e) => act(() => adminStaffSetShift(m.email, e.target.value), `Shift set for ${m.email}.`)}>
                  <option value="">No shift</option>
                  {SHIFTS.map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              </div>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              {m.status === 'active' && <button onClick={() => act(() => adminStaffDisable(m.email), `Disabled ${m.email}.`)} className="rounded-lg border border-[#23252c] px-3 py-1">Disable</button>}
              {m.status === 'disabled' && <button onClick={() => act(() => adminStaffEnable(m.email), `Enabled ${m.email}.`)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 font-semibold">Enable</button>}
              {m.status === 'fired' && <button onClick={() => act(() => adminStaffRehire(m.email), `Re-hired ${m.email}.`)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 font-semibold">Re-hire</button>}
              {m.status !== 'fired' && (
                <>
                  <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-2 py-1" placeholder="Fire reason (required)" value={fireReason[m.email] || ''} onChange={(e) => setFireReason((r) => ({ ...r, [m.email]: e.target.value }))} />
                  <button onClick={() => act(() => adminStaffFire(m.email, fireReason[m.email] || ''), `Fired ${m.email}.`)} disabled={!(fireReason[m.email] || '').trim()} className="rounded-lg border border-red-500/50 px-3 py-1 text-red-400 disabled:opacity-50">Fire</button>
                </>
              )}
              <button onClick={() => act(() => adminStaffResetTotp(m.email), `2FA reset for ${m.email}. They must set it up again at sign-in.`)} className="rounded-lg border border-[#23252c] px-3 py-1">Reset 2FA</button>
              <button onClick={() => act(() => adminStaffResendInvite(m.email), `Invite link re-sent for ${m.email}.`)} className="rounded-lg border border-[#23252c] px-3 py-1">Resend invite</button>
              <button onClick={() => act(() => adminStaffRevokeInvite(m.email), `Invite revoked for ${m.email}.`)} className="rounded-lg border border-[#23252c] px-3 py-1">Revoke invite</button>
            </div>
          </div>
        ))}
        {members.length === 0 && <p className="text-sm text-white/50">No staff members yet. Invite the first one above.</p>}
      </div>
    </AdminShell>
  );
}

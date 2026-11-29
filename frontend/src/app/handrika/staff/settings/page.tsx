'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminStaffSettings, adminStaffUpdateSettings, adminStaffAgreement, adminStaffUpdateAgreement,
  adminChatSettings, adminChatUpdateSettings, type StaffSettings, type StaffAgreement,
} from '@/lib/api';

/** Admin staff settings: email/phone verification on/off for
 *  staff, the staff agreement text (editing it bumps the version,
 *  so every member must accept again), and the live-chat switch. */
export default function AdminStaffSettings() {
  const [settings, setSettings] = useState<StaffSettings | null>(null);
  const [agreement, setAgreement] = useState<StaffAgreement | null>(null);
  const [agreementText, setAgreementText] = useState('');
  const [acceptances, setAcceptances] = useState<{ email: string; version: number; accepted_at: string }[]>([]);
  const [chatEnabled, setChatEnabled] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const [s, a, c] = await Promise.all([adminStaffSettings(), adminStaffAgreement(), adminChatSettings()]);
      setSettings(s.settings);
      setAgreement(a.agreement);
      setAgreementText(a.agreement.text);
      setAcceptances(a.acceptances);
      setChatEnabled(c.enabled);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load settings.');
    }
  }

  useEffect(() => { load(); }, []);

  async function toggle(key: 'staff_email_verification_enabled' | 'staff_phone_verification_enabled') {
    if (!settings) return;
    try {
      const d = await adminStaffUpdateSettings({ [key]: !settings[key] });
      setSettings(d.settings);
      setMessage('Saved.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    }
  }

  async function saveAgreement() {
    setError(''); setMessage('');
    try {
      const d = await adminStaffUpdateAgreement(agreementText);
      setAgreement(d.agreement);
      setMessage(`Agreement updated to version ${d.agreement.version}. Every member must accept it again.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the agreement.');
    }
  }

  async function toggleChat() {
    try {
      const d = await adminChatUpdateSettings(!chatEnabled);
      setChatEnabled(d.enabled);
      setMessage(d.enabled ? 'Live chat enabled — the chat icon now shows on the site.' : 'Live chat disabled.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    }
  }

  return (
    <AdminShell active="staff-settings" title="Staff settings" description="Verification switches, the staff agreement, and live chat.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="space-y-4">
        <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
          <h2 className="font-semibold">Verification for staff</h2>
          <div className="mt-2 flex flex-col gap-2 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={settings?.staff_email_verification_enabled ?? false} onChange={() => toggle('staff_email_verification_enabled')} />
              Email verification required for staff
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={settings?.staff_phone_verification_enabled ?? false} onChange={() => toggle('staff_phone_verification_enabled')} />
              Phone verification required for staff
            </label>
          </div>
          <p className="mt-2 text-sm text-white/50">When a switch is off, staff sign in without that check. When it is on, a member who has not verified cannot sign in until they do.</p>
        </div>
        <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
          <h2 className="font-semibold">Live chat</h2>
          <label className="mt-2 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={chatEnabled} onChange={toggleChat} />
            Live chat enabled (chat icon shows on the site)
          </label>
        </div>
        <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
          <h2 className="font-semibold">Staff agreement {agreement ? `(version ${agreement.version})` : ''}</h2>
          <textarea className="mt-2 block w-full rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" rows={10} value={agreementText} onChange={(e) => setAgreementText(e.target.value)} />
          <button onClick={saveAgreement} className="mt-2 rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold">Save agreement (new version)</button>
          <h3 className="mt-4 font-semibold">Who accepted</h3>
          <div className="mt-1 space-y-1">
            {acceptances.map((a) => (
              <p key={a.email} className="text-sm">{a.email} — version {a.version} — {new Date(a.accepted_at).toLocaleString()}</p>
            ))}
            {acceptances.length === 0 && <p className="text-sm text-white/50">Nobody accepted yet.</p>}
          </div>
        </div>
      </div>
    </AdminShell>
  );
}

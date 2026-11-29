'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffGetAgreement, staffAcceptAgreement, type StaffAgreement } from '@/lib/api';

/** Staff agreement: read the rules, then accept. Acceptance is
 *  saved (who, which version, when) and a new version re-locks the
 *  account until it is accepted again. */
export default function StaffAgreementPage() {
  const [agreement, setAgreement] = useState<StaffAgreement | null>(null);
  const [acceptedVersion, setAcceptedVersion] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const d = await staffGetAgreement();
      setAgreement(d.agreement);
      setAcceptedVersion(d.accepted_version);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the agreement.');
    }
  }

  useEffect(() => { load(); }, []);

  async function accept() {
    if (!agreement) return;
    setBusy(true); setError(''); setMessage('');
    try {
      await staffAcceptAgreement(agreement.version);
      setMessage('Agreement accepted.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save your acceptance.');
    }
    setBusy(false);
  }

  const accepted = agreement && acceptedVersion === agreement.version;

  return (
    <StaffShell active="agreement">
      <h1 className="text-xl font-semibold">Staff agreement</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {message && <p className="mt-2 text-sm text-green-400">{message}</p>}
      {agreement && (
        <div className="mt-4 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
          <p className="text-sm text-white/60">Version {agreement.version} — {accepted ? 'you accepted this version.' : 'you have not accepted this version yet.'}</p>
          <pre className="mt-3 whitespace-pre-wrap text-sm leading-relaxed">{agreement.text}</pre>
          {!accepted && (
            <button onClick={accept} disabled={busy} className="mt-4 rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">I agree</button>
          )}
        </div>
      )}
    </StaffShell>
  );
}

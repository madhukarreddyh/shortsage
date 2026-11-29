'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffGetKyc, staffSubmitKyc, type StaffKycRecord } from '@/lib/api';

/** Staff KYC: choose Aadhaar, PAN or Driving Licence, upload front
 *  + back + a live photo, and your real name as on the document.
 *  Documents are encrypted on the server and only the admin can
 *  open them. Until the admin approves, role features stay locked
 *  and the page says "Your verification is under review." */
const DOC_TYPES = [
  { id: 'aadhaar', label: 'Aadhaar card' },
  { id: 'pan', label: 'PAN card' },
  { id: 'driving_licence', label: 'Driving Licence' },
];

export default function StaffKycPage() {
  const [record, setRecord] = useState<StaffKycRecord | null>(null);
  const [docType, setDocType] = useState('aadhaar');
  const [realName, setRealName] = useState('');
  const [files, setFiles] = useState<{ front?: File; back?: File; live?: File }>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const d = await staffGetKyc();
      setRecord(d.record);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load your verification.');
    }
  }

  useEffect(() => { load(); }, []);

  async function submit() {
    if (!files.front || !files.back || !files.live) { setError('Upload all three photos: front, back and a live photo.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      const form = new FormData();
      form.append('document_type', docType);
      form.append('real_name', realName);
      form.append('front', files.front);
      form.append('back', files.back);
      form.append('live', files.live);
      const d = await staffSubmitKyc(form);
      setRecord(d.record);
      setMessage('Submitted. Your verification is under review.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not submit.');
    }
    setBusy(false);
  }

  const canSubmit = !record || record.status === 'rejected';

  return (
    <StaffShell active="kyc">
      <h1 className="text-xl font-semibold">Verification (KYC)</h1>
      <p className="mt-1 text-sm text-white/60">Your documents are encrypted and only the admin can open them. They are never shown to other staff.</p>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {message && <p className="mt-2 text-sm text-green-400">{message}</p>}
      {record && (
        <div className="mt-4 rounded-xl border border-[#23252c] bg-[#15161b] p-4 text-sm">
          <p>Status: <b>{record.status}</b> — {DOC_TYPES.find((d) => d.id === record.document_type)?.label} — {record.real_name}</p>
          {record.status === 'pending' && <p className="mt-1 text-yellow-400">Your verification is under review.</p>}
          {record.status === 'rejected' && <p className="mt-1 text-red-400">Your verification was rejected. {record.reviewer_notes ? `Reason: ${record.reviewer_notes}` : 'Contact the admin.'} You can submit again below.</p>}
          {record.status === 'approved' && <p className="mt-1 text-green-400">Your verification is approved.</p>}
        </div>
      )}
      {canSubmit && (
        <div className="mt-4 flex flex-col gap-3 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
          <label className="text-sm">Document
            <select className="mt-1 block w-full rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" value={docType} onChange={(e) => setDocType(e.target.value)}>
              {DOC_TYPES.map((d) => <option key={d.id} value={d.id}>{d.label}</option>)}
            </select>
          </label>
          <label className="text-sm">Real name (exactly as on the document)
            <input className="mt-1 block w-full rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" value={realName} onChange={(e) => setRealName(e.target.value)} />
          </label>
          {(['front', 'back', 'live'] as const).map((k) => (
            <label key={k} className="text-sm capitalize">{k === 'live' ? 'Live photo' : `${k} photo`}
              <input type="file" accept="image/jpeg,image/png,image/webp" className="mt-1 block w-full text-sm" onChange={(e) => setFiles((f) => ({ ...f, [k]: e.target.files?.[0] }))} />
            </label>
          ))}
          <button onClick={submit} disabled={busy || !realName.trim()} className="rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Submit for verification</button>
        </div>
      )}
    </StaffShell>
  );
}

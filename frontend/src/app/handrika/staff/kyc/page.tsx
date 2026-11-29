'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffKyc, adminStaffKycReview, adminStaffKycDocumentUrl, type StaffKycRecord } from '@/lib/api';

/** Admin KYC review: see every pending verification, open the
 *  encrypted documents (each view is audit-logged), then approve
 *  or reject with a reason. Documents are never shown to staff. */
export default function AdminStaffKyc() {
  const [records, setRecords] = useState<StaffKycRecord[]>([]);
  const [filter, setFilter] = useState('pending');
  const [reason, setReason] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await adminStaffKyc(filter || undefined);
      setRecords(d.records);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load verifications.');
    }
  }

  useEffect(() => { load(); }, [filter]);

  async function review(id: string, approve: boolean) {
    setError(''); setMessage('');
    try {
      await adminStaffKycReview(id, approve, reason[id] || '');
      setMessage(approve ? 'Approved.' : 'Rejected.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the review.');
    }
  }

  return (
    <AdminShell active="staff-kyc" title="Staff verification (KYC)" description="Review identity documents. Every document view is logged.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="mb-4 flex gap-2">
        {['pending', 'approved', 'rejected', ''].map((f) => (
          <button key={f} onClick={() => setFilter(f)} className={`rounded-lg px-3 py-1 text-sm ${filter === f ? 'bg-[#c9f24b] text-black font-semibold' : 'border border-[#23252c]'}`}>
            {f === '' ? 'All' : f}
          </button>
        ))}
      </div>
      <div className="space-y-3">
        {records.map((r) => (
          <div key={r.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-4 text-sm">
            <b>{r.name}</b> <span className="text-white/60">({r.email})</span>
            <p className="mt-1">{r.document_type} — {r.real_name} — <b>{r.status}</b></p>
            {r.reviewer_notes && <p className="text-white/60">Notes: {r.reviewer_notes}</p>}
            <div className="mt-2 flex flex-wrap gap-2">
              {(['front', 'back', 'live'] as const).map((k) => (
                <a key={k} href={adminStaffKycDocumentUrl(r.id, k)} target="_blank" rel="noreferrer" className="rounded-lg border border-[#23252c] px-3 py-1 capitalize">View {k}</a>
              ))}
            </div>
            {r.status === 'pending' && (
              <div className="mt-2 flex flex-wrap gap-2">
                <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-1" placeholder="Reason (needed to reject)" value={reason[r.id] || ''} onChange={(e) => setReason((x) => ({ ...x, [r.id]: e.target.value }))} />
                <button onClick={() => review(r.id, true)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 font-semibold">Approve</button>
                <button onClick={() => review(r.id, false)} disabled={!(reason[r.id] || '').trim()} className="rounded-lg border border-red-500/50 px-3 py-1 text-red-400 disabled:opacity-50">Reject</button>
              </div>
            )}
          </div>
        ))}
        {records.length === 0 && <p className="text-sm text-white/50">No verifications in this list.</p>}
      </div>
    </AdminShell>
  );
}

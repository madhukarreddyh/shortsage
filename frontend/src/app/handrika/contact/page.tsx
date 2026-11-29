'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminFetchContactSubmissions, adminMarkContactReplied, type ContactSubmission } from '@/lib/api';

/** Admin list of contact-form submissions (Business enquiries and
 *  support messages). Newest first, with a "Mark as replied"
 *  action per row. */
export default function AdminContact() {
  const [rows, setRows] = useState<ContactSubmission[] | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busyId, setBusyId] = useState('');

  async function load() {
    try {
      // Newest first: the server returns stored order, so sort here.
      const rows = await adminFetchContactSubmissions();
      setRows([...rows].sort((a, b) => b.created_at - a.created_at));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load contact messages.');
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function markReplied(id: string) {
    setBusyId(id);
    setError('');
    setMessage('');
    try {
      const updated = await adminMarkContactReplied(id);
      setRows((prev) => (prev ?? []).map((r) => (r.id === id ? updated : r)));
      setMessage(`Marked as replied: ${updated.name} (${updated.email}).`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not mark as replied.');
    }
    setBusyId('');
  }

  const newCount = (rows ?? []).filter((r) => r.status === 'new').length;

  return (
    <AdminShell active="contact" title="Contact messages" description="Business enquiries and support messages from the contact form — newest first.">
      {error && <p role="alert" className="mb-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mb-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {rows === null ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-gray-400">No contact messages yet.</p>
      ) : (
        <>
          <p className="mb-4 text-sm text-gray-400">{newCount} new · {rows.length} total</p>
          <ul className="space-y-4">
            {rows.map((r) => (
              <li key={r.id} className={`rounded-2xl border p-5 ${r.status === 'new' ? 'border-white/10 bg-[var(--ss-surface)]' : 'border-white/5 bg-white/[0.02] opacity-75'}`}>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="font-semibold text-white">{r.name} <span className="font-normal text-gray-400">· {r.email}</span></p>
                    <p className="mt-1 text-sm text-gray-400">
                      {r.company ? `${r.company} · ` : ''}Plan interest: {r.plan_interest}
                      {r.minutes_per_month !== null && r.minutes_per_month !== undefined ? ` · ~${r.minutes_per_month.toLocaleString('en-IN')} video min/month` : ''}
                    </p>
                  </div>
                  <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${r.status === 'new' ? 'bg-[var(--ss-accent)] text-black' : 'bg-gray-600 text-white'}`}>
                    {r.status === 'new' ? 'New' : 'Replied'}
                  </span>
                </div>
                <p className="mt-3 whitespace-pre-wrap text-sm leading-relaxed text-gray-300">{r.message}</p>
                <div className="mt-3 flex flex-wrap items-center gap-3">
                  <span className="text-xs text-gray-500">{new Date(r.created_at * 1000).toLocaleString('en-IN')}</span>
                  <a href={`mailto:${r.email}`} className="text-sm text-brand underline underline-offset-2">Reply by email</a>
                  {r.status === 'new' && (
                    <button type="button" className="btn-ghost" onClick={() => markReplied(r.id)} disabled={busyId === r.id}>
                      {busyId === r.id ? 'Marking…' : 'Mark as replied'}
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </AdminShell>
  );
}

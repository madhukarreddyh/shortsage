'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminDownloadSupportAttachment, adminFetchBusinessContacts, adminFetchSupportTickets,
  adminFetchSupportTicket, adminGetSupportSettings, adminMarkBusinessContactReplied,
  adminReplySupportTicket, adminUpdateSupportSettings, adminUpdateSupportTicketStatus,
  type BusinessContactRequest, type SupportSettings, type SupportTicket, type SupportTicketStatus,
} from '@/lib/api';

/** Admin support inbox — separate tabs for support tickets and
 *  Business contact requests (they are different stores and must
 *  never be mixed), plus the upload-cap settings. A ticket's
 *  attachments are deleted from disk the moment it is resolved or
 *  closed; the thread keeps the file names as a record. */

const STATUS_LABELS: Record<SupportTicketStatus, string> = {
  open: 'Open',
  in_progress: 'In progress',
  resolved: 'Resolved',
  closed: 'Closed',
};

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function formatTime(ts: number): string {
  return new Date(ts * 1000).toLocaleString('en-IN');
}

export default function AdminSupport() {
  const [tab, setTab] = useState<'tickets' | 'business' | 'settings'>('tickets');
  const [tickets, setTickets] = useState<SupportTicket[] | null>(null);
  const [statusFilter, setStatusFilter] = useState('');
  const [selected, setSelected] = useState<SupportTicket | null>(null);
  const [business, setBusiness] = useState<BusinessContactRequest[] | null>(null);
  const [settings, setSettings] = useState<SupportSettings | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busyId, setBusyId] = useState('');

  const [reply, setReply] = useState('');
  const [replyStatus, setReplyStatus] = useState('');
  const [replyFiles, setReplyFiles] = useState<FileList | null>(null);

  const [imageMb, setImageMb] = useState('');
  const [videoMb, setVideoMb] = useState('');
  const [perUpload, setPerUpload] = useState('');
  const [perTicket, setPerTicket] = useState('');

  async function loadTickets(filter: string) {
    try {
      setTickets(await adminFetchSupportTickets(filter || undefined));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load tickets.');
    }
  }

  async function loadBusiness() {
    try {
      setBusiness(await adminFetchBusinessContacts());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load Business requests.');
    }
  }

  async function loadSettings() {
    try {
      const s = await adminGetSupportSettings();
      setSettings(s);
      setImageMb(String(s.max_image_bytes / (1024 * 1024)));
      setVideoMb(String(s.max_video_bytes / (1024 * 1024)));
      setPerUpload(String(s.max_files_per_upload));
      setPerTicket(String(s.max_files_per_ticket));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load settings.');
    }
  }

  useEffect(() => { loadTickets(''); loadBusiness(); loadSettings(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function openTicket(id: string) {
    setError('');
    try {
      setSelected(await adminFetchSupportTicket(id));
      setReply(''); setReplyStatus(''); setReplyFiles(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not open the ticket.');
    }
  }

  async function submitReply(e: React.FormEvent) {
    e.preventDefault();
    if (!selected) return;
    setError(''); setMessage(''); setBusyId(selected.id);
    try {
      const form = new FormData();
      form.append('message', reply);
      if (replyStatus) form.append('status', replyStatus);
      if (replyFiles) for (const f of Array.from(replyFiles)) form.append('files', f);
      const updated = await adminReplySupportTicket(selected.id, form);
      setSelected(updated);
      setTickets((prev) => (prev ?? []).map((t) => (t.id === updated.id ? updated : t)));
      setReply(''); setReplyStatus(''); setReplyFiles(null);
      const el = document.getElementById('admin-reply-files') as HTMLInputElement | null;
      if (el) el.value = '';
      setMessage(`Replied on ticket: ${updated.subject}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not send the reply.');
    }
    setBusyId('');
  }

  async function setStatus(id: string, status: SupportTicketStatus) {
    setError(''); setMessage(''); setBusyId(id);
    try {
      const updated = await adminUpdateSupportTicketStatus(id, status);
      setSelected(updated);
      setTickets((prev) => (prev ?? []).map((t) => (t.id === updated.id ? updated : t)));
      setMessage(`Ticket ${STATUS_LABELS[status].toLowerCase()}${status === 'resolved' || status === 'closed' ? ' — attachments deleted from disk.' : '.'}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change the status.');
    }
    setBusyId('');
  }

  async function markBusinessReplied(id: string) {
    setError(''); setMessage(''); setBusyId(id);
    try {
      const updated = await adminMarkBusinessContactReplied(id);
      setBusiness((prev) => (prev ?? []).map((r) => (r.id === id ? updated : r)));
      setMessage(`Marked as replied: ${updated.company} (${updated.contact_email}).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not mark as replied.');
    }
    setBusyId('');
  }

  async function saveSettings(e: React.FormEvent) {
    e.preventDefault();
    setError(''); setMessage('');
    try {
      const updated = await adminUpdateSupportSettings({
        max_image_bytes: Math.round(Number(imageMb) * 1024 * 1024),
        max_video_bytes: Math.round(Number(videoMb) * 1024 * 1024),
        max_files_per_upload: Number(perUpload),
        max_files_per_ticket: Number(perTicket),
      });
      setSettings(updated);
      setMessage('Upload caps saved.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save settings.');
    }
  }

  const openCount = (tickets ?? []).filter((t) => t.status === 'open').length;
  const newBusiness = (business ?? []).filter((r) => r.status === 'new').length;

  return (
    <AdminShell active="support" title="Support tickets" description="Customer support tickets and Business contact requests — separate inboxes, newest first.">
      {error && <p role="alert" className="mb-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mb-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <div className="mb-4 flex flex-wrap gap-2">
        <button type="button" onClick={() => setTab('tickets')} className={tab === 'tickets' ? 'btn-primary' : 'btn-ghost'}>Tickets{tickets !== null ? ` (${tickets.length})` : ''}</button>
        <button type="button" onClick={() => setTab('business')} className={tab === 'business' ? 'btn-primary' : 'btn-ghost'}>Business contacts{business !== null ? ` (${newBusiness} new)` : ''}</button>
        <button type="button" onClick={() => setTab('settings')} className={tab === 'settings' ? 'btn-primary' : 'btn-ghost'}>Upload settings</button>
      </div>

      {tab === 'tickets' && selected === null && (
        <>
          <label className="mb-4 block text-sm text-gray-300">
            Filter by status
            <select
              value={statusFilter}
              onChange={(e) => { setStatusFilter(e.target.value); loadTickets(e.target.value); }}
              className="ml-2 rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white"
            >
              <option value="">All statuses</option>
              <option value="open">Open</option>
              <option value="in_progress">In progress</option>
              <option value="resolved">Resolved</option>
              <option value="closed">Closed</option>
            </select>
          </label>
          {tickets === null ? (
            <p className="text-sm text-gray-400">Loading…</p>
          ) : tickets.length === 0 ? (
            <p className="text-sm text-gray-400">No tickets yet.</p>
          ) : (
            <>
              <p className="mb-4 text-sm text-gray-400">{openCount} open · {tickets.length} total</p>
              <ul className="space-y-3">
                {tickets.map((t) => (
                  <li key={t.id}>
                    <button type="button" onClick={() => openTicket(t.id)} className="w-full rounded-2xl border border-white/10 bg-[var(--ss-surface)] p-4 text-left hover:border-white/25">
                      <span className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-white">{t.subject}</span>
                        <span className="rounded-full bg-[var(--ss-accent)] px-2.5 py-0.5 text-[11px] font-semibold text-black">{STATUS_LABELS[t.status]}</span>
                      </span>
                      <span className="mt-1 block text-sm text-gray-400">{t.user_email} · {t.category} · {t.messages.length} message{t.messages.length === 1 ? '' : 's'} · {formatTime(t.updated_at)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}

      {tab === 'tickets' && selected !== null && (
        <>
          <button type="button" onClick={() => setSelected(null)} className="btn-ghost mb-4 text-sm">← Back to tickets</button>
          <div className="rounded-2xl border border-white/10 bg-[var(--ss-surface)] p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="font-semibold text-white">{selected.subject}</h2>
                <p className="mt-1 text-sm text-gray-400">{selected.user_email} · {selected.category} · opened {formatTime(selected.created_at)}</p>
              </div>
              <span className="rounded-full bg-[var(--ss-accent)] px-2.5 py-0.5 text-[11px] font-semibold text-black">{STATUS_LABELS[selected.status]}</span>
            </div>
            {selected.attachments_deleted && (
              <p className="mt-3 rounded-lg border border-white/10 bg-white/[0.02] p-3 text-sm text-gray-300">Attachments on this ticket were deleted from disk when it was solved.</p>
            )}
            <ul className="mt-4 space-y-4">
              {selected.messages.map((m) => (
                <li key={m.id} className={`rounded-xl border p-4 ${m.author === 'admin' ? 'border-brand bg-brand-soft' : 'border-white/5 bg-white/[0.02]'}`}>
                  <p className="text-xs font-semibold text-gray-400">{m.author === 'admin' ? 'Support (admin)' : selected.user_email} · {formatTime(m.created_at)}</p>
                  <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-gray-200">{m.message}</p>
                  {m.attachments.length > 0 && (
                    <ul className="mt-3 space-y-1">
                      {m.attachments.map((a) => (
                        <li key={a.id} className="text-sm">
                          {a.deleted ? (
                            <span className="text-gray-500">{a.filename} · {formatBytes(a.size_bytes)} · deleted after solving</span>
                          ) : (
                            <button type="button" className="text-brand underline underline-offset-2" onClick={() => adminDownloadSupportAttachment(selected.id, a.id, a.filename).catch((e) => setError(e instanceof Error ? e.message : 'Download failed.'))}>
                              {a.filename} · {a.kind} · {formatBytes(a.size_bytes)}
                            </button>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                </li>
              ))}
            </ul>
            <form onSubmit={submitReply} className="mt-5">
              <label className="block text-sm text-gray-300">
                Reply
                <textarea value={reply} onChange={(e) => setReply(e.target.value)} required minLength={1} maxLength={5000} rows={3} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
              </label>
              <label className="mt-3 block text-sm text-gray-300">
                Change status with this reply (optional)
                <select value={replyStatus} onChange={(e) => setReplyStatus(e.target.value)} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white">
                  <option value="">Keep current status</option>
                  <option value="in_progress">In progress</option>
                  <option value="resolved">Resolved (deletes attachments)</option>
                  <option value="closed">Closed (deletes attachments)</option>
                </select>
              </label>
              <label className="mt-3 block text-sm text-gray-300">
                Attach images or videos (optional)
                <input id="admin-reply-files" type="file" multiple accept="image/*,video/*" onChange={(e) => setReplyFiles(e.target.files)} className="mt-1 w-full text-sm text-gray-300" />
              </label>
              <button type="submit" className="btn-primary mt-4" disabled={busyId === selected.id}>{busyId === selected.id ? 'Sending…' : 'Send reply'}</button>
            </form>
            <div className="mt-4 flex flex-wrap gap-2">
              <span className="text-sm text-gray-400">Set status:</span>
              {(['open', 'in_progress', 'resolved', 'closed'] as SupportTicketStatus[]).map((s) => (
                <button key={s} type="button" className="btn-ghost text-sm" disabled={busyId === selected.id || selected.status === s} onClick={() => setStatus(selected.id, s)}>
                  {STATUS_LABELS[s]}
                </button>
              ))}
            </div>
          </div>
        </>
      )}

      {tab === 'business' && (
        <>
          {business === null ? (
            <p className="text-sm text-gray-400">Loading…</p>
          ) : business.length === 0 ? (
            <p className="text-sm text-gray-400">No Business requests yet.</p>
          ) : (
            <>
              <p className="mb-4 text-sm text-gray-400">{newBusiness} new · {business.length} total</p>
              <ul className="space-y-4">
                {business.map((r) => (
                  <li key={r.id} className={`rounded-2xl border p-5 ${r.status === 'new' ? 'border-white/10 bg-[var(--ss-surface)]' : 'border-white/5 bg-white/[0.02] opacity-75'}`}>
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <p className="font-semibold text-white">{r.name} <span className="font-normal text-gray-400">· {r.contact_email}</span></p>
                        <p className="mt-1 text-sm text-gray-400">{r.company} · team of {r.team_size} · account {r.user_email}</p>
                      </div>
                      <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${r.status === 'new' ? 'bg-[var(--ss-accent)] text-black' : 'bg-gray-600 text-white'}`}>
                        {r.status === 'new' ? 'New' : 'Replied'}
                      </span>
                    </div>
                    <p className="mt-3 whitespace-pre-wrap text-sm leading-relaxed text-gray-300">{r.message}</p>
                    <div className="mt-3 flex flex-wrap items-center gap-3">
                      <span className="text-xs text-gray-500">{formatTime(r.created_at)}</span>
                      <a href={`mailto:${r.contact_email}`} className="text-sm text-brand underline underline-offset-2">Reply by email</a>
                      {r.status === 'new' && (
                        <button type="button" className="btn-ghost" onClick={() => markBusinessReplied(r.id)} disabled={busyId === r.id}>
                          {busyId === r.id ? 'Marking…' : 'Mark as replied'}
                        </button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}

      {tab === 'settings' && (
        <form onSubmit={saveSettings} className="max-w-lg rounded-2xl border border-white/10 bg-[var(--ss-surface)] p-5">
          <h2 className="font-semibold text-white">Upload caps for ticket attachments</h2>
          <p className="mt-1 text-sm text-gray-400">Files bigger than these limits are rejected with a clear message. Changes apply immediately.</p>
          {settings === null ? (
            <p className="mt-4 text-sm text-gray-400">Loading…</p>
          ) : (
            <>
              <label className="mt-4 block text-sm text-gray-300">
                Max image size (MB)
                <input value={imageMb} onChange={(e) => setImageMb(e.target.value)} required type="number" min={0.001} max={50} step="any" className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
              </label>
              <label className="mt-3 block text-sm text-gray-300">
                Max video size (MB)
                <input value={videoMb} onChange={(e) => setVideoMb(e.target.value)} required type="number" min={0.001} max={500} step="any" className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
              </label>
              <label className="mt-3 block text-sm text-gray-300">
                Max files per upload
                <input value={perUpload} onChange={(e) => setPerUpload(e.target.value)} required type="number" min={1} max={10} step={1} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
              </label>
              <label className="mt-3 block text-sm text-gray-300">
                Max files per ticket
                <input value={perTicket} onChange={(e) => setPerTicket(e.target.value)} required type="number" min={1} max={20} step={1} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
              </label>
              <button type="submit" className="btn-primary mt-4">Save settings</button>
            </>
          )}
        </form>
      )}
    </AdminShell>
  );
}

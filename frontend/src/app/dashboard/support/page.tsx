'use client';
import { useEffect, useState } from 'react';
import {
  closeSupportTicket, createSupportTicket, downloadSupportAttachment,
  fetchMyBusinessContacts, fetchSubscription, fetchSupportTicket, fetchSupportTickets,
  replySupportTicket, submitBusinessContact, SUPPORT_CATEGORIES,
  type BusinessContactRequest, type SupportTicket, type SupportTicketStatus,
} from '@/lib/api';

/** Customer support: open a ticket (category + message, optional
 *  image/video attachments), follow the reply thread, close it when
 *  done. Attachments are deleted from the server automatically when
 *  the ticket is solved — the thread keeps the file names, not the
 *  bytes. Business-plan users also get a separate Business contact
 *  form below; everyone else uses the public contact page. */

const STATUS_LABELS: Record<SupportTicketStatus, string> = {
  open: 'Open',
  in_progress: 'In progress',
  resolved: 'Resolved',
  closed: 'Closed',
};

const CATEGORY_LABELS: Record<string, string> = Object.fromEntries(
  SUPPORT_CATEGORIES.map((c) => [c.value, c.label]),
);

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function formatTime(ts: number): string {
  return new Date(ts * 1000).toLocaleString('en-IN');
}

export default function SupportPage() {
  const [tickets, setTickets] = useState<SupportTicket[] | null>(null);
  const [selected, setSelected] = useState<SupportTicket | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [isBusiness, setIsBusiness] = useState(false);
  const [businessRows, setBusinessRows] = useState<BusinessContactRequest[] | null>(null);

  const [category, setCategory] = useState('video_problem');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [files, setFiles] = useState<FileList | null>(null);
  const [reply, setReply] = useState('');
  const [replyFiles, setReplyFiles] = useState<FileList | null>(null);

  const [bizName, setBizName] = useState('');
  const [bizCompany, setBizCompany] = useState('');
  const [bizTeam, setBizTeam] = useState('');
  const [bizEmail, setBizEmail] = useState('');
  const [bizMessage, setBizMessage] = useState('');

  async function load() {
    try {
      setTickets(await fetchSupportTickets());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load your tickets.');
    }
    try {
      const sub = await fetchSubscription();
      if (sub.plan_slug === 'enterprise') {
        setIsBusiness(true);
        setBusinessRows(await fetchMyBusinessContacts());
      }
    } catch {
      // A visitor without a subscription simply sees no Business form.
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function openTicket(id: string) {
    setError('');
    try {
      setSelected(await fetchSupportTicket(id));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not open the ticket.');
    }
  }

  async function submitTicket(e: React.FormEvent) {
    e.preventDefault();
    setError(''); setMessage(''); setBusy(true);
    try {
      const form = new FormData();
      form.append('category', category);
      form.append('subject', subject);
      form.append('message', body);
      if (files) for (const f of Array.from(files)) form.append('files', f);
      const created = await createSupportTicket(form);
      setTickets((prev) => (prev ? [created, ...prev] : [created]));
      setSelected(created);
      setSubject(''); setBody(''); setFiles(null);
      const fileInput = document.getElementById('ticket-files') as HTMLInputElement | null;
      if (fileInput) fileInput.value = '';
      setMessage('Ticket created. We will reply here — you will also get a notification.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create the ticket.');
    }
    setBusy(false);
  }

  async function submitReply(e: React.FormEvent) {
    e.preventDefault();
    if (!selected) return;
    setError(''); setMessage(''); setBusy(true);
    try {
      const form = new FormData();
      form.append('message', reply);
      if (replyFiles) for (const f of Array.from(replyFiles)) form.append('files', f);
      const updated = await replySupportTicket(selected.id, form);
      setSelected(updated);
      setTickets((prev) => (prev ?? []).map((t) => (t.id === updated.id ? updated : t)));
      setReply(''); setReplyFiles(null);
      const replyInput = document.getElementById('reply-files') as HTMLInputElement | null;
      if (replyInput) replyInput.value = '';
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not send the reply.');
    }
    setBusy(false);
  }

  async function closeTicket() {
    if (!selected) return;
    setError(''); setMessage(''); setBusy(true);
    try {
      const updated = await closeSupportTicket(selected.id);
      setSelected(updated);
      setTickets((prev) => (prev ?? []).map((t) => (t.id === updated.id ? updated : t)));
      setMessage('Ticket closed. Attached files were deleted automatically.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not close the ticket.');
    }
    setBusy(false);
  }

  async function submitBusiness(e: React.FormEvent) {
    e.preventDefault();
    setError(''); setMessage(''); setBusy(true);
    try {
      const created = await submitBusinessContact({
        name: bizName,
        company: bizCompany,
        team_size: Number(bizTeam),
        contact_email: bizEmail,
        message: bizMessage,
      });
      setBusinessRows((prev) => (prev ? [created, ...prev] : [created]));
      setBizName(''); setBizCompany(''); setBizTeam(''); setBizEmail(''); setBizMessage('');
      setMessage('Business request sent. The team will reply to your contact email.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not send the Business request.');
    }
    setBusy(false);
  }

  const solved = selected !== null && (selected.status === 'resolved' || selected.status === 'closed');

  return (
    <main className="mx-auto max-w-3xl px-4 py-8">
      <h1 className="text-2xl font-bold">Support</h1>
      <p className="mt-1 text-sm text-gray-400">
        Open a ticket and we will reply here. You also get a notification when we reply or resolve it.
      </p>
      {error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      {selected === null ? (
        <>
          <form onSubmit={submitTicket} className="mt-6 rounded-2xl border border-white/10 bg-[var(--ss-surface)] p-5">
            <h2 className="font-semibold text-white">Open a new ticket</h2>
            <label className="mt-4 block text-sm text-gray-300">
              Category
              <select value={category} onChange={(e) => setCategory(e.target.value)} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white">
                {SUPPORT_CATEGORIES.map((c) => (
                  <option key={c.value} value={c.value}>{c.label}</option>
                ))}
              </select>
            </label>
            <label className="mt-3 block text-sm text-gray-300">
              Subject
              <input value={subject} onChange={(e) => setSubject(e.target.value)} required maxLength={200} placeholder="Short summary of the problem" className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
            </label>
            <label className="mt-3 block text-sm text-gray-300">
              What happened?
              <textarea value={body} onChange={(e) => setBody(e.target.value)} required minLength={10} maxLength={5000} rows={4} placeholder="Describe the problem — at least 10 characters." className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
            </label>
            <label className="mt-3 block text-sm text-gray-300">
              Attach images or videos (optional)
              <input id="ticket-files" type="file" multiple accept="image/*,video/*" onChange={(e) => setFiles(e.target.files)} className="mt-1 w-full text-sm text-gray-300" />
            </label>
            <p className="mt-2 text-xs text-gray-500">Images up to 10 MB, videos up to 100 MB, max 5 files. Files are deleted automatically after your ticket is solved.</p>
            <button type="submit" className="btn-primary mt-4" disabled={busy}>{busy ? 'Creating…' : 'Create ticket'}</button>
          </form>

          <h2 className="mt-8 font-semibold text-white">Your tickets</h2>
          {tickets === null ? (
            <p className="mt-3 text-sm text-gray-400">Loading…</p>
          ) : tickets.length === 0 ? (
            <p className="mt-3 text-sm text-gray-400">No tickets yet.</p>
          ) : (
            <ul className="mt-3 space-y-3">
              {tickets.map((t) => (
                <li key={t.id}>
                  <button type="button" onClick={() => openTicket(t.id)} className="w-full rounded-2xl border border-white/10 bg-[var(--ss-surface)] p-4 text-left hover:border-white/25">
                    <span className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-white">{t.subject}</span>
                      <span className="rounded-full bg-[var(--ss-accent)] px-2.5 py-0.5 text-[11px] font-semibold text-black">{STATUS_LABELS[t.status]}</span>
                    </span>
                    <span className="mt-1 block text-sm text-gray-400">{CATEGORY_LABELS[t.category] ?? t.category} · {t.messages.length} message{t.messages.length === 1 ? '' : 's'} · {formatTime(t.updated_at)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}

          {isBusiness && (
            <section className="mt-8 rounded-2xl border border-white/10 bg-[var(--ss-surface)] p-5">
              <h2 className="font-semibold text-white">Business contact</h2>
              <p className="mt-1 text-sm text-gray-400">For Business plan users — a separate request to the ShortSage team, not a support ticket.</p>
              <form onSubmit={submitBusiness} className="mt-4">
                <label className="block text-sm text-gray-300">
                  Your name
                  <input value={bizName} onChange={(e) => setBizName(e.target.value)} required maxLength={100} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
                </label>
                <label className="mt-3 block text-sm text-gray-300">
                  Company name
                  <input value={bizCompany} onChange={(e) => setBizCompany(e.target.value)} required maxLength={120} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
                </label>
                <label className="mt-3 block text-sm text-gray-300">
                  Team size
                  <input value={bizTeam} onChange={(e) => setBizTeam(e.target.value)} required type="number" min={1} max={100000} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
                </label>
                <label className="mt-3 block text-sm text-gray-300">
                  Contact email
                  <input value={bizEmail} onChange={(e) => setBizEmail(e.target.value)} required type="email" maxLength={254} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
                </label>
                <label className="mt-3 block text-sm text-gray-300">
                  Message
                  <textarea value={bizMessage} onChange={(e) => setBizMessage(e.target.value)} required minLength={10} maxLength={2000} rows={3} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
                </label>
                <button type="submit" className="btn-primary mt-4" disabled={busy}>{busy ? 'Sending…' : 'Send Business request'}</button>
              </form>
              {businessRows !== null && businessRows.length > 0 && (
                <ul className="mt-5 space-y-2">
                  {businessRows.map((r) => (
                    <li key={r.id} className="rounded-xl border border-white/5 bg-white/[0.02] p-3 text-sm text-gray-300">
                      {r.company} · team of {r.team_size} · {r.status === 'new' ? 'Sent' : 'Replied'} · {formatTime(r.created_at)}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
        </>
      ) : (
        <>
          <button type="button" onClick={() => setSelected(null)} className="btn-ghost mt-6 text-sm">← Back to tickets</button>
          <div className="mt-4 rounded-2xl border border-white/10 bg-[var(--ss-surface)] p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="font-semibold text-white">{selected.subject}</h2>
                <p className="mt-1 text-sm text-gray-400">{CATEGORY_LABELS[selected.category] ?? selected.category} · opened {formatTime(selected.created_at)}</p>
              </div>
              <span className="rounded-full bg-[var(--ss-accent)] px-2.5 py-0.5 text-[11px] font-semibold text-black">{STATUS_LABELS[selected.status]}</span>
            </div>
            {solved && (
              <p className="mt-3 rounded-lg border border-white/10 bg-white/[0.02] p-3 text-sm text-gray-300">
                This ticket is {STATUS_LABELS[selected.status].toLowerCase()}. Files you attached were deleted automatically when it was solved.
              </p>
            )}
            <ul className="mt-4 space-y-4">
              {selected.messages.map((m) => (
                <li key={m.id} className={`rounded-xl border p-4 ${m.author === 'admin' ? 'border-brand bg-brand-soft' : 'border-white/5 bg-white/[0.02]'}`}>
                  <p className="text-xs font-semibold text-gray-400">{m.author === 'admin' ? 'ShortSage support' : 'You'} · {formatTime(m.created_at)}</p>
                  <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-gray-200">{m.message}</p>
                  {m.attachments.length > 0 && (
                    <ul className="mt-3 space-y-1">
                      {m.attachments.map((a) => (
                        <li key={a.id} className="text-sm">
                          {a.deleted ? (
                            <span className="text-gray-500">{a.filename} · {formatBytes(a.size_bytes)} · deleted after solving</span>
                          ) : (
                            <button type="button" className="text-brand underline underline-offset-2" onClick={() => downloadSupportAttachment(selected.id, a.id, a.filename).catch((e) => setError(e instanceof Error ? e.message : 'Download failed.'))}>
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
            {!solved && (
              <form onSubmit={submitReply} className="mt-5">
                <label className="block text-sm text-gray-300">
                  Your reply
                  <textarea value={reply} onChange={(e) => setReply(e.target.value)} required minLength={1} maxLength={5000} rows={3} className="mt-1 w-full rounded-lg border border-white/10 bg-[var(--ss-canvas)] px-3 py-2 text-white" />
                </label>
                <label className="mt-3 block text-sm text-gray-300">
                  Attach images or videos (optional)
                  <input id="reply-files" type="file" multiple accept="image/*,video/*" onChange={(e) => setReplyFiles(e.target.files)} className="mt-1 w-full text-sm text-gray-300" />
                </label>
                <div className="mt-4 flex flex-wrap gap-3">
                  <button type="submit" className="btn-primary" disabled={busy}>{busy ? 'Sending…' : 'Send reply'}</button>
                  <button type="button" className="btn-ghost" onClick={closeTicket} disabled={busy}>Close ticket</button>
                </div>
              </form>
            )}
          </div>
        </>
      )}
    </main>
  );
}

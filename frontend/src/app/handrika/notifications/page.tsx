'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import {
  adminFetchNotifications, adminMarkNotificationRead, adminMarkAllNotificationsRead,
  adminBroadcast, getAdminSession, type NotificationItem, type BroadcastResult,
} from '@/lib/api';

/** Admin notifications: the admin inbox (refunds, payments, task
 *  failures — everything addressed to "admin") plus the broadcast
 *  composer. A broadcast is how a new release or a new Terms
 *  version is announced — it fans out to one row per recipient.
 *  Email: the result says honestly how many emails were sent vs
 *  skipped (SMTP is not configured today, so broadcasts record
 *  "skipped-no-smtp" and still deliver in-app). */
const TYPE_LABELS: Record<string, string> = {
  task: 'Task', payment: 'Payment', refund: 'Refund', referral: 'Referral',
  plan: 'Plan', update: 'Update', terms: 'Terms', beta: 'Beta',
};

function emailStatusText(status: NotificationItem['email_status']): string {
  switch (status) {
    case 'sent': return 'Email sent';
    case 'skipped-no-smtp': return 'Email skipped — no SMTP configured';
    case 'failed': return 'Email failed';
    default: return 'No email for this type';
  }
}

export default function AdminNotificationsPage() {
  const [items, setItems] = useState<NotificationItem[] | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [audience, setAudience] = useState('all');
  const [customEmail, setCustomEmail] = useState('');
  const [type, setType] = useState('update');
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [link, setLink] = useState('');
  const [busy, setBusy] = useState(false);
  const [lastResult, setLastResult] = useState<BroadcastResult | null>(null);

  async function load() {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setItems(await adminFetchNotifications(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load admin notifications.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function handleRead(item: NotificationItem) {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first.');
      await adminMarkNotificationRead(session.token, item.id);
      setItems((prev) => prev?.map((n) => (n.id === item.id ? { ...n, read: true } : n)) ?? null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not mark as read.');
    }
  }

  async function handleReadAll() {
    setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first.');
      const n = await adminMarkAllNotificationsRead(session.token);
      setItems((prev) => prev?.map((x) => ({ ...x, read: true })) ?? null);
      setMessage(n > 0 ? `${n} admin notification${n === 1 ? '' : 's'} marked as read.` : 'Nothing unread.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not mark all as read.');
    }
  }

  async function handleBroadcast() {
    setError(''); setMessage(''); setLastResult(null);
    const target = audience === 'email' ? customEmail.trim().toLowerCase() : audience;
    if (audience === 'email' && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(target)) {
      setError('Enter a valid email address for a single-user broadcast.');
      return;
    }
    if (!title.trim() || !body.trim()) {
      setError('Title and message are both required.');
      return;
    }
    setBusy(true);
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first.');
      const result = await adminBroadcast(session.token, {
        audience: target, type, title: title.trim(), body: body.trim(),
        link: link.trim() || null,
      });
      setLastResult(result);
      setMessage(`Broadcast sent to ${result.recipients} user${result.recipients === 1 ? '' : 's'}.`);
      setTitle(''); setBody(''); setLink('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Broadcast failed.');
    } finally {
      setBusy(false);
    }
  }

  const unread = items?.filter((n) => !n.read).length ?? 0;

  return (
    <AdminShell active="notifications" title="Notifications" description="Admin inbox and broadcast announcements.">
      {error && <p className="mb-4 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-sm text-rose-300">{error}</p>}
      {message && <p className="mb-4 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-sm text-emerald-300">{message}</p>}

      <section className="card">
        <h2 className="text-lg font-semibold text-[#F8FAFC]">Send an announcement</h2>
        <p className="mt-1 text-sm text-[#94A3B8]">
          This is how a new release or a new Terms version is announced — the broadcast fans out to one notification per user.
          Email is sent only when SMTP is configured; without it, the in-app notification still delivers and the result says so honestly.
        </p>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="broadcast-audience">Audience</label>
            <select id="broadcast-audience" value={audience} onChange={(e) => setAudience(e.target.value)} className="input">
              <option value="all">All users</option>
              <option value="paid">Paid users only</option>
              <option value="free">Free users only</option>
              <option value="email">One user (email)</option>
            </select>
          </div>
          <div>
            <label className="label" htmlFor="broadcast-type">Type</label>
            <select id="broadcast-type" value={type} onChange={(e) => setType(e.target.value)} className="input">
              <option value="update">Update / release</option>
              <option value="terms">New Terms &amp; Conditions</option>
              <option value="beta">New beta feature</option>
              <option value="payment">Payment</option>
              <option value="refund">Refund</option>
              <option value="task">Task</option>
            </select>
          </div>
        </div>
        {audience === 'email' && (
          <div className="mt-4">
            <label className="label" htmlFor="broadcast-email">User email</label>
            <input id="broadcast-email" type="email" value={customEmail} onChange={(e) => setCustomEmail(e.target.value)} placeholder="user@example.com" className="input" />
          </div>
        )}
        <div className="mt-4">
          <label className="label" htmlFor="broadcast-title">Title</label>
          <input id="broadcast-title" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} placeholder="What changed?" className="input" />
        </div>
        <div className="mt-4">
          <label className="label" htmlFor="broadcast-body">Message</label>
          <textarea id="broadcast-body" value={body} onChange={(e) => setBody(e.target.value)} maxLength={1000} rows={3} placeholder="One or two plain sentences." className="input" />
        </div>
        <div className="mt-4">
          <label className="label" htmlFor="broadcast-link">Link (optional)</label>
          <input id="broadcast-link" value={link} onChange={(e) => setLink(e.target.value)} maxLength={300} placeholder="/dashboard/upgrade" className="input" />
        </div>
        <button type="button" onClick={handleBroadcast} disabled={busy} className="btn-primary mt-4">
          {busy ? 'Sending…' : 'Send broadcast'}
        </button>
        {lastResult && (
          <p className="mt-3 text-sm text-[#94A3B8]">
            Delivered to {lastResult.recipients} user{lastResult.recipients === 1 ? '' : 's'} ·
            emails sent {lastResult.emails_sent} · skipped {lastResult.emails_skipped} (no SMTP) · failed {lastResult.emails_failed}
          </p>
        )}
      </section>

      <section className="card mt-6">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold text-[#F8FAFC]">Admin inbox {unread > 0 && <span className="ml-1 rounded-full bg-[#7C3AED] px-2 py-0.5 text-xs font-semibold text-white">{unread} unread</span>}</h2>
          <button type="button" onClick={handleReadAll} className="btn-ghost text-sm">Mark all read</button>
        </div>
        {items === null ? (
          <p className="mt-4 text-sm text-[#94A3B8]">Loading…</p>
        ) : items.length === 0 ? (
          <p className="mt-4 text-sm text-[#94A3B8]">No admin notifications yet. Refunds, failed payments and similar events will land here.</p>
        ) : (
          <ul className="mt-4 space-y-3">
            {items.map((item) => (
              <li key={item.id} className={`rounded-xl border p-4 ${item.read ? 'border-[#262B3D] bg-[#0F1117]' : 'border-[#7C3AED]/50 bg-[#7C3AED]/10'}`}>
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded-full bg-white/10 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-[#E3E1E9]">
                        {TYPE_LABELS[item.type] ?? item.type}
                      </span>
                      {!item.read && <span className="rounded-full bg-[#7C3AED] px-2 py-0.5 text-[11px] font-semibold text-white">New</span>}
                      <span className="text-xs text-[#64748B]">{new Date(item.created_at).toLocaleString()}</span>
                    </div>
                    <p className="mt-2 font-semibold text-[#F8FAFC]">{item.title}</p>
                    <p className="mt-1 text-sm text-[#94A3B8]">{item.body}</p>
                    <p className="mt-2 text-xs text-[#64748B]">{emailStatusText(item.email_status)}</p>
                  </div>
                  {!item.read && (
                    <button type="button" onClick={() => handleRead(item)} className="btn-ghost shrink-0 text-xs">Mark read</button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </AdminShell>
  );
}

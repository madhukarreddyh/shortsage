'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import {
  fetchNotifications, markNotificationRead, markAllNotificationsRead,
  type NotificationItem,
} from '@/lib/api';

/** The user's notification inbox. Server-side data only — this page
 *  just displays it. Unread items are highlighted; opening one (or
 *  pressing Mark read) marks it read. */
const TYPE_LABELS: Record<string, string> = {
  task: 'Task', payment: 'Payment', refund: 'Refund', referral: 'Referral',
  plan: 'Plan', update: 'Update', terms: 'Terms', beta: 'Beta',
};

export default function NotificationsPage() {
  const [items, setItems] = useState<NotificationItem[] | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      setItems(await fetchNotifications());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load notifications.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function handleRead(item: NotificationItem) {
    if (item.read) return;
    try {
      await markNotificationRead(item.id);
      setItems((prev) => prev?.map((n) => (n.id === item.id ? { ...n, read: true } : n)) ?? null);
    } catch {
      // The link still opens; the inbox refreshes next visit.
    }
  }

  async function handleReadAll() {
    setError(''); setMessage('');
    try {
      const n = await markAllNotificationsRead();
      setItems((prev) => prev?.map((x) => ({ ...x, read: true })) ?? null);
      setMessage(n > 0 ? `${n} notification${n === 1 ? '' : 's'} marked as read.` : 'Nothing unread.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not mark all as read.');
    }
  }

  return (
    <main className="mx-auto max-w-3xl px-4 py-8">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold">Notifications</h1>
        <button type="button" onClick={handleReadAll} className="btn-ghost text-sm">
          Mark all read
        </button>
      </div>
      <p className="mt-1 text-sm text-zinc-400">
        Refunds, payments, referral rewards, plan changes, finished tasks and new updates — everything in one place.
      </p>
      {error && <p className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-sm text-red-300">{error}</p>}
      {message && <p className="mt-4 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-sm text-emerald-300">{message}</p>}
      {items === null ? (
        <p className="mt-6 text-sm text-zinc-400">Loading…</p>
      ) : items.length === 0 ? (
        <div className="card mt-6">
          <p className="text-sm text-zinc-400">No notifications yet. When a render finishes, a payment goes through or a new update ships, it will show up here.</p>
        </div>
      ) : (
        <ul className="mt-6 space-y-3">
          {items.map((item) => (
            <li key={item.id} className={`card ${item.read ? '' : 'border-violet-500/50 bg-violet-500/5'}`}>
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-full bg-white/10 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-zinc-300">
                      {TYPE_LABELS[item.type] ?? item.type}
                    </span>
                    {!item.read && <span className="rounded-full bg-violet-600 px-2 py-0.5 text-[11px] font-semibold text-white">New</span>}
                    <span className="text-xs text-zinc-500">{new Date(item.created_at).toLocaleString()}</span>
                  </div>
                  <p className="mt-2 font-semibold text-white">{item.title}</p>
                  <p className="mt-1 text-sm text-zinc-300">{item.body}</p>
                  {item.link && (
                    <Link href={item.link} onClick={() => handleRead(item)} className="mt-2 inline-block text-sm font-semibold text-violet-400 hover:text-violet-300">
                      Open →
                    </Link>
                  )}
                </div>
                {!item.read && (
                  <button type="button" onClick={() => handleRead(item)} className="btn-ghost shrink-0 text-xs">
                    Mark read
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}

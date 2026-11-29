"use client";

import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { Bell } from 'lucide-react';
import { fetchNotifications, fetchUnreadCount, markAllNotificationsRead, markNotificationRead } from '@/lib/api';
import type { NotificationItem } from '@/lib/api';

/** The user bell: unread-count badge + a dropdown of the latest
 * notifications. Clicking one marks it read; "Mark all read"
 * clears the badge. Links through to /dashboard/notifications for
 * the full list. */
export default function NotificationBell() {
  const [unread, setUnread] = useState(0);
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);

  async function refreshCount() {
    try {
      setUnread(await fetchUnreadCount());
    } catch {
      // Not signed in (or the backend is down): the bell stays quiet.
    }
  }

  useEffect(() => {
    refreshCount();
    const t = setInterval(refreshCount, 60000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    function onDocClick(e: MouseEvent) {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, []);

  async function openDropdown() {
    const next = !open;
    setOpen(next);
    if (next) {
      setLoading(true);
      try {
        setItems((await fetchNotifications()).slice(0, 8));
      } catch {
        setItems([]);
      } finally {
        setLoading(false);
      }
    }
  }

  async function handleOpen(item: NotificationItem) {
    if (!item.read) {
      try {
        await markNotificationRead(item.id);
        setUnread((u) => Math.max(0, u - 1));
        setItems((prev) => prev.map((n) => (n.id === item.id ? { ...n, read: true } : n)));
      } catch {
        // Reading failure is not worth blocking the link.
      }
    }
  }

  async function handleMarkAll() {
    try {
      await markAllNotificationsRead();
      setUnread(0);
      setItems((prev) => prev.map((n) => ({ ...n, read: true })));
    } catch {
      // Leave the badge as-is; the notifications page retries.
    }
  }

  return (
    <div className="relative" ref={boxRef}>
      <button
        type="button"
        onClick={openDropdown}
        aria-label={unread > 0 ? `Notifications, ${unread} unread` : 'Notifications'}
        className="relative rounded-lg p-2 text-[var(--ss-muted)] transition hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)]"
      >
        <Bell className="h-4 w-4" />
        {unread > 0 && (
          <span className="absolute right-0.5 top-1 flex h-4 min-w-4 items-center justify-center rounded-full border-2 border-[var(--ss-sidebar)] bg-[var(--ss-accent)] px-1 text-[10px] font-bold text-black">
            {unread > 99 ? '99+' : unread}
          </span>
        )}
      </button>
      {open && (
        <div className="surface absolute right-0 z-50 mt-2 w-80 overflow-hidden shadow-2xl">
          <div className="flex items-center justify-between border-b border-[var(--ss-line)] px-4 py-2.5">
            <span className="text-sm font-semibold text-[var(--ss-text)]">Notifications</span>
            <button type="button" onClick={handleMarkAll} className="text-xs font-semibold text-brand hover:underline">
              Mark all read
            </button>
          </div>
          {loading ? (
            <p className="px-4 py-6 text-sm text-[var(--ss-muted)]">Loading…</p>
          ) : items.length === 0 ? (
            <p className="px-4 py-6 text-sm text-[var(--ss-muted)]">No notifications yet — we&apos;ll let you know here when a render finishes or something needs your attention.</p>
          ) : (
            <ul className="max-h-80 overflow-y-auto">
              {items.map((item) => (
                <li key={item.id} className="border-b border-[var(--ss-line)] last:border-0">
                  <Link
                    href={item.link || '/dashboard/notifications'}
                    onClick={() => handleOpen(item)}
                    className={`block px-4 py-3 hover:bg-[var(--ss-raised)] ${item.read ? '' : 'bg-brand-soft'}`}
                  >
                    <p className="text-sm font-medium text-[var(--ss-text)]">{item.title}</p>
                    <p className="mt-0.5 line-clamp-2 text-xs text-[var(--ss-muted)]">{item.body}</p>
                  </Link>
                </li>
              ))}
            </ul>
          )}
          <Link
            href="/dashboard/notifications"
            onClick={() => setOpen(false)}
            className="block border-t border-[var(--ss-line)] px-4 py-2.5 text-center text-sm font-semibold text-brand hover:underline"
          >
            View all notifications
          </Link>
        </div>
      )}
    </div>
  );
}

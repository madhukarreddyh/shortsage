"use client";

import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { Bell } from 'lucide-react';
import { adminFetchNotifications } from '@/lib/api';
import type { NotificationItem } from '@/lib/api';

/** The admin bell: unread-count badge for the admin inbox +
 * dropdown of the latest admin notifications. Links through to
 * /handrika/notifications for the full inbox + broadcast composer.
 * (Mark-read happens on that page — the bell is a glance, not an
 * inbox.) */
export default function AdminNotificationBell() {
  const [unread, setUnread] = useState(0);
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);

  async function refresh() {
    try {
      const all = await adminFetchNotifications();
      setUnread(all.filter((n) => !n.read).length);
      setItems(all.slice(0, 8));
    } catch {
      // The bell stays quiet when the inbox cannot load.
    }
  }

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 60000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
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
      await refresh();
      setLoading(false);
    }
  }

  return (
    <div className="relative" ref={boxRef}>
      <button
        type="button"
        onClick={openDropdown}
        aria-label={unread > 0 ? `Admin notifications, ${unread} unread` : 'Admin notifications'}
        className="relative rounded-lg p-2 text-[var(--ss-muted)] transition hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)]"
      >
        <Bell size={18} />
        {unread > 0 && (
          <span className="absolute -right-0.5 -top-0.5 flex h-5 min-w-5 items-center justify-center rounded-full bg-[var(--ss-accent)] px-1 text-[11px] font-semibold text-black">
            {unread > 99 ? '99+' : unread}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 z-50 mt-2 w-80 overflow-hidden rounded-xl border border-[var(--ss-line)] bg-[var(--ss-surface)] shadow-2xl">
          <div className="flex items-center justify-between border-b border-[var(--ss-line)] px-4 py-2.5">
            <span className="text-sm font-semibold text-[var(--ss-text)]">Admin notifications</span>
          </div>
          {loading ? (
            <p className="px-4 py-6 text-sm text-[var(--ss-muted)]">Loading…</p>
          ) : items.length === 0 ? (
            <p className="px-4 py-6 text-sm text-[var(--ss-muted)]">No admin notifications yet.</p>
          ) : (
            <ul className="max-h-80 overflow-y-auto">
              {items.map((item) => (
                <li key={item.id} className="border-b border-[var(--ss-line)] last:border-0">
                  <Link
                    href="/handrika/notifications"
                    onClick={() => setOpen(false)}
                    className={`block px-4 py-3 hover:bg-[var(--ss-raised)] ${item.read ? '' : 'bg-[var(--ss-accent-soft)]'}`}
                  >
                    <p className="text-sm font-medium text-[var(--ss-text)]">{item.title}</p>
                    <p className="mt-0.5 line-clamp-2 text-xs text-[var(--ss-muted)]">{item.body}</p>
                  </Link>
                </li>
              ))}
            </ul>
          )}
          <Link
            href="/handrika/notifications"
            onClick={() => setOpen(false)}
            className="block border-t border-[var(--ss-line)] px-4 py-2.5 text-center text-sm text-[var(--ss-accent-text)] hover:text-[var(--ss-accent-text)]"
          >
            Open admin inbox
          </Link>
        </div>
      )}
    </div>
  );
}

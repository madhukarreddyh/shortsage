'use client';
import { useEffect, useState } from 'react';
import { Wrench } from 'lucide-react';
import { fetchMaintenanceStatus, type MaintenanceStatus } from '@/lib/api';

/** Friendly "we'll be back soon" page. It reads the live status from
 *  the API (the admin's message, not a hardcoded one) and polls every
 *  30 seconds — the moment maintenance ends, the page reloads itself
 *  and the user is back in the app. If the API cannot be reached it
 *  shows the default message instead of an error. */
export default function MaintenancePage() {
  const [status, setStatus] = useState<MaintenanceStatus | null>(null);
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    let alive = true;
    async function poll() {
      const s = await fetchMaintenanceStatus();
      if (!alive) return;
      setStatus(s);
      setChecked(true);
      if (s && !s.enabled) window.location.reload();
    }
    void poll();
    const timer = setInterval(() => void poll(), 30000);
    return () => { alive = false; clearInterval(timer); };
  }, []);

  const message = status?.message ?? 'ShortSage is under maintenance — we’ll be back soon.';
  const retryMinutes = status ? Math.max(1, Math.round(status.retry_after_seconds / 60)) : 15;

  return (
    <div className="mx-auto flex min-h-[70vh] max-w-2xl flex-col items-center justify-center px-4 py-16 text-center">
      <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-brand-soft text-brand" aria-hidden="true"><Wrench size={30} /></div>
      <h1 className="page-title mt-6 md:text-4xl">We’ll be back soon</h1>
      <p className="lede mt-3">{message}</p>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">
        We’re updating ShortSage to make it better. Please try again in about {retryMinutes} minute{retryMinutes === 1 ? '' : 's'} — this page checks automatically.
      </p>
      {checked && status && !status.enabled && (
        <p role="status" className="mt-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">Maintenance is over — loading ShortSage…</p>
      )}
      <button className="btn-brand mt-6 justify-center" onClick={() => window.location.reload()}>Check again</button>
      <p className="mt-4 text-xs text-[var(--ss-faint)]">Your videos, clips and account are safe — maintenance never deletes anything.</p>
    </div>
  );
}

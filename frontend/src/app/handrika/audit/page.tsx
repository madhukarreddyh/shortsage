'use client';
import AdminShell from '@/components/AdminShell';
import { useCallback, useEffect, useState } from 'react';
import { ScrollText } from 'lucide-react';
import {
  fetchAdminAudit, type AdminAuditEvent,
} from '@/lib/api';

const SOURCES = [
  { value: 'all', label: 'All logs' },
  { value: 'admin', label: 'Admin actions' },
  { value: 'payments', label: 'Payments' },
  { value: 'credits', label: 'Credits & plans' },
  { value: 'country', label: 'Country' },
  { value: 'devices', label: 'Devices' },
];

function fmtTime(ev: AdminAuditEvent): string {
  if (ev.at) {
    const d = new Date(ev.at);
    if (!Number.isNaN(d.getTime())) return d.toLocaleString();
  }
  if (ev.ts) return new Date(ev.ts * 1000).toLocaleString();
  return '—';
}

export default function AdminAuditLog() {
  const [events, setEvents] = useState<AdminAuditEvent[]>([]);
  const [source, setSource] = useState('all');
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async (src: string) => {
    setError('');
    try {
      setEvents(await fetchAdminAudit(200, src));
      setLoaded(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the audit log.');
    }
  }, []);

  useEffect(() => { load(source); }, [load, source]);

  return (
    <AdminShell active="audit" title="Audit log" description="Every admin action, payment, credit and plan change — newest first.">
      <div className="mt-2 flex gap-3 rounded-xl border border-[var(--ss-accent)] bg-[var(--ss-accent-soft)] p-4">
        <ScrollText size={20} className="mt-0.5 shrink-0 text-[var(--ss-accent-text)]" />
        <p className="text-sm leading-relaxed text-[var(--ss-text)]">
          Read-only: there is no way to edit or delete audit entries from the admin panel or the API.
          Admin actions record who did it (the signed-in admin&apos;s email, or &ldquo;admin&rdquo; when no email was recorded),
          what changed and when. Key and secret values are never written to any audit log —
          only that keys were saved and which fields.
        </p>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-2">
        {SOURCES.map((s) => (
          <button
            key={s.value}
            type="button"
            onClick={() => setSource(s.value)}
            className={`rounded-[10px] border px-3 py-1 text-sm ${source === s.value ? 'border-[var(--ss-accent)] bg-[var(--ss-accent-soft)] font-semibold text-[var(--ss-accent-text)]' : 'border-[var(--ss-line)] text-[var(--ss-text)]'}`}
          >
            {s.label}
          </button>
        ))}
        <button type="button" onClick={() => load(source)} className="ml-auto rounded-lg border border-[var(--ss-line)] px-3 py-1 text-sm text-[var(--ss-text)]">
          Refresh
        </button>
      </div>

      {error && <p className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {!loaded && !error && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading audit log…</p>}
      {loaded && events.length === 0 && (
        <p className="mt-4 text-sm text-[var(--ss-muted)]">No audit entries yet for this log.</p>
      )}
      {events.length > 0 && (
        <div className="mt-4 overflow-x-auto rounded-xl border border-[var(--ss-line)]">
          <table className="w-full min-w-[640px] text-left text-sm">
            <thead>
              <tr className="border-b border-[var(--ss-line)] text-[var(--ss-muted)]">
                <th className="px-3 py-2 font-medium">When</th>
                <th className="px-3 py-2 font-medium">Log</th>
                <th className="px-3 py-2 font-medium">Event</th>
                <th className="px-3 py-2 font-medium">Who</th>
                <th className="px-3 py-2 font-medium">What changed</th>
              </tr>
            </thead>
            <tbody>
              {events.map((ev, i) => (
                <tr key={`${ev.ts}-${ev.event}-${i}`} className="border-b border-[var(--ss-line)] align-top">
                  <td className="whitespace-nowrap px-3 py-2 text-[var(--ss-muted)]">{fmtTime(ev)}</td>
                  <td className="whitespace-nowrap px-3 py-2 text-[var(--ss-muted)]">{ev.source}</td>
                  <td className="whitespace-nowrap px-3 py-2 font-mono text-xs text-[var(--ss-text)]">{ev.event}</td>
                  <td className="whitespace-nowrap px-3 py-2 text-[var(--ss-text)]">{ev.email ?? '—'}</td>
                  <td className="px-3 py-2 text-[var(--ss-text)]">{ev.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </AdminShell>
  );
}

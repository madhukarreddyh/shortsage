'use client';
import { useEffect, useState } from 'react';
import { fetchSecurityHallOfFame, type HallOfFameEntry } from '@/lib/api';

/** Public hall of fame: names/handles of researchers the admin
 *  publicly thanked — only with their consent, and only the name. */
export default function SecurityHallOfFame() {
  const [entries, setEntries] = useState<HallOfFameEntry[] | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchSecurityHallOfFame()
      .then((rows) => { if (!cancelled) setEntries(rows); })
      .catch(() => { if (!cancelled) setEntries([]); });
    return () => { cancelled = true; };
  }, []);

  if (entries === null) {
    return <p className="text-sm text-gray-400">Loading…</p>;
  }
  if (entries.length === 0) {
    return <p className="text-sm text-gray-400">No one listed yet. Be the first to help make ShortSage safer.</p>;
  }
  return (
    <ul className="space-y-2">
      {entries.map((e, i) => (
        <li key={`${e.name}-${i}`} className="flex flex-wrap items-center gap-2 rounded-xl border border-white/10 bg-white/[0.03] px-3 py-2 text-sm">
          <span className="font-semibold text-white">{e.name}</span>
          <span className="rounded-full bg-white/10 px-2 py-0.5 text-[11px] font-semibold text-gray-300">{e.severity}</span>
          <span className="text-xs text-gray-500">{e.status === 'rewarded' ? 'Rewarded' : 'Fixed'}</span>
        </li>
      ))}
    </ul>
  );
}

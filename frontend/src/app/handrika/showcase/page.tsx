'use client';

import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { fetchAdminShowcase, type AdminShowcase } from '@/lib/api';

/** Admin read-only view of the automated weekly showcase: the
 *  current week's set and every past week. The showcase picks
 *  itself every Monday 00:00 IST — best clips by virality score,
 *  no repeats while fresh clips remain, previous weeks' clips
 *  reused only on shortage. There is deliberately no picking UI
 *  here and no way to change the set from this page. */
export default function AdminShowcasePage() {
  const [data, setData] = useState<AdminShowcase | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let live = true;
    fetchAdminShowcase()
      .then((d) => {
        if (live) setData(d);
      })
      .catch((e: unknown) => {
        if (live) setError(e instanceof Error ? e.message : 'Could not load the showcase.');
      });
    return () => {
      live = false;
    };
  }, []);

  const current = data?.current;
  const history = data?.history ?? [];

  return (
    <AdminShell active="showcase" title="Showcase" description="The home-page clip showcase, picked automatically every week. Best clips by virality score, no repeats while fresh clips remain, previous weeks' clips reused only on shortage. No manual picking.">
      {error && <p className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-300">{error}</p>}
      {!data && !error && <p className="text-sm text-[var(--ss-muted)]">Loading…</p>}
      {current && (
        <>
          <section className="rounded-2xl border border-white/10 bg-[#101014] p-6">
            <h2 className="text-lg font-bold text-white">This week</h2>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">
              Week starting {current.week_key} (Monday 00:00 IST) · {current.clips.length} clips
              {current.creators.length > 0
                ? ` · ${current.creators.length} featured creator${current.creators.length === 1 ? '' : 's'}`
                : ' · no featured creators yet — the creators row is hidden on the home page until a real user clip is featured'}
            </p>
            <ul className="mt-4 space-y-2">
              {current.clips.map((clip) => (
                <li key={clip.id} className="flex flex-wrap items-center gap-3 rounded-xl border border-white/10 bg-black/40 px-4 py-3">
                  <span className="rounded-full bg-[#c9f24b] px-2 py-0.5 text-[11px] font-bold text-black">SCORE {clip.score ?? '—'}</span>
                  <span className="text-sm font-semibold text-white">{clip.title}</span>
                  <span className="text-xs text-[var(--ss-muted)]">{clip.duration} · {clip.source === 'stock' ? 'Stock demo' : 'User clip'}</span>
                </li>
              ))}
            </ul>
            {current.creators.length > 0 && (
              <>
                <h3 className="mt-6 text-sm font-bold text-white">Featured creators</h3>
                <ul className="mt-2 space-y-1">
                  {current.creators.map((c) => (
                    <li key={c.name} className="text-sm text-[var(--ss-muted)]">
                      {c.name}
                      {c.subscribers != null ? ` · ${c.subscribers} subscribers` : ''}
                      {c.platform ? ` · ${c.platform}` : ''}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </section>

          <section className="mt-6 rounded-2xl border border-white/10 bg-[#101014] p-6">
            <h2 className="text-lg font-bold text-white">Past weeks</h2>
            {history.length === 0 ? (
              <p className="mt-2 text-sm text-[var(--ss-muted)]">No past weeks yet.</p>
            ) : (
              <ul className="mt-4 space-y-4">
                {history.map((week) => (
                  <li key={week.week_key}>
                    <p className="text-sm font-semibold text-white">Week starting {week.week_key}</p>
                    <p className="mt-1 text-sm text-[var(--ss-muted)]">
                      {week.clips.length > 0
                        ? week.clips.map((c) => c.title).join(' · ')
                        : week.clip_ids.join(', ')}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </AdminShell>
  );
}

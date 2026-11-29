'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  fetchTranslationSettings, fetchTranslationUsage, updateTranslationSettings,
  type TranslationSettings, type TranslationUsage,
} from '@/lib/api';

/** Admin — caption translation (Phase 5). The weekly AI token cap
 *  (editable) and per-user token usage for the current week.
 *  Translations are AI-generated and must be reviewed before
 *  publishing — the note below says so, and every translated track
 *  in the clip editor carries the same label. */
export default function AdminTranslationPage() {
  const [settings, setSettings] = useState<TranslationSettings | null>(null);
  const [usage, setUsage] = useState<TranslationUsage | null>(null);
  const [capInput, setCapInput] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [s, u] = await Promise.all([fetchTranslationSettings(), fetchTranslationUsage()]);
        if (!alive) return;
        setSettings(s);
        setUsage(u);
        setCapInput(String(s.weekly_token_cap));
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : 'Could not load translation settings.');
      }
    })();
    return () => { alive = false; };
  }, []);

  async function saveCap() {
    const cap = Number(capInput);
    if (!Number.isInteger(cap) || cap < 0) {
      setError('The weekly token cap must be a whole number of tokens (0 or more).');
      return;
    }
    setSaving(true); setMessage(''); setError('');
    try {
      const s = await updateTranslationSettings({ weekly_token_cap: cap });
      setSettings(s);
      setCapInput(String(s.weekly_token_cap));
      setMessage(`Weekly token cap saved — ${s.weekly_token_cap.toLocaleString()} tokens per user per week.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the token cap.');
    }
    setSaving(false);
  }

  return (
    <AdminShell active="translation" title="Caption translation" description="AI translation of clip captions — weekly token cap and per-user usage.">
      <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
        Translations are AI-generated and must be reviewed before publishing — every translated track in the clip editor
        carries the label “AI translation. Please review before publishing.” The token cap below is per user per week
        (the week is 7 days from the user&apos;s billing date, the same anchor as the minutes system).
      </p>
      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="mt-4 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-4">
        <h2 className="text-base font-semibold">Weekly token cap</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          Each user may spend this many AI tokens on caption translation per week. A translation that would take a user
          over the cap is refused with a plain message naming the cap.
        </p>
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <div>
            <label className="field-label" htmlFor="translation-cap">Tokens per user per week</label>
            <input
              id="translation-cap"
              type="number"
              min={0}
              step={1}
              className="field w-48"
              value={capInput}
              onChange={(e) => setCapInput(e.target.value)}
            />
          </div>
          <button className="btn-brand justify-center" onClick={saveCap} disabled={saving}>
            {saving ? 'Saving…' : 'Save cap'}
          </button>
        </div>
        {settings && (
          <p className="mt-2 text-xs text-[var(--ss-muted)]">Current cap: {settings.weekly_token_cap.toLocaleString()} tokens per user per week.</p>
        )}
      </section>

      <section className="mt-4 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-4">
        <h2 className="text-base font-semibold">Per-user usage this week</h2>
        {!usage ? (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading usage…</p>
        ) : usage.rows.length === 0 ? (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">No translation tokens used by anyone this week.</p>
        ) : (
          <>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">
              {usage.users} user{usage.users === 1 ? '' : 's'} · {usage.tokens_used.toLocaleString()} tokens used in total this week.
            </p>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full min-w-[520px] text-left text-sm">
                <thead>
                  <tr className="border-b border-[var(--ss-line)] text-[var(--ss-muted)]">
                    <th className="py-2 pr-3 font-medium">User</th>
                    <th className="py-2 pr-3 font-medium">Week starting</th>
                    <th className="py-2 pr-3 font-medium">Tokens used</th>
                    <th className="py-2 pr-3 font-medium">Cap</th>
                    <th className="py-2 font-medium">Remaining</th>
                  </tr>
                </thead>
                <tbody>
                  {usage.rows.map((row) => (
                    <tr key={row.user_email} className="border-b border-[var(--ss-line)] last:border-0">
                      <td className="py-2 pr-3">{row.user_email}</td>
                      <td className="py-2 pr-3">{row.week_start.slice(0, 10)}</td>
                      <td className="py-2 pr-3 tabular-nums">{row.tokens_used.toLocaleString()}</td>
                      <td className="py-2 pr-3 tabular-nums">{row.weekly_token_cap.toLocaleString()}</td>
                      <td className="py-2 tabular-nums">{row.tokens_remaining.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </AdminShell>
  );
}

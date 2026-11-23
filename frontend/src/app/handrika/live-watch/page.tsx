'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import {
  adminFetchLiveWatch, adminStopLiveWatch, adminUpdateLiveWatchSettings,
  getAdminSession, type LiveWatchSession, type LiveWatchSettings,
} from '@/lib/api';

/** Admin — Live Watch (Phase 8A). Active sessions with per-session
 *  quota used, a kill-switch button per session, the quota ledger,
 *  and the settings. The beta feature itself (live_watch, OFF by
 *  default) is created and enabled on the beta-features page — never
 *  auto-created. */
export default function AdminLiveWatchPage() {
  const [data, setData] = useState<{
    sessions: LiveWatchSession[]; active_count: number;
    quota: { total_units: number; by_method: Record<string, number> };
    quota_stop_at: number; settings: LiveWatchSettings; feature_id: string | null;
  } | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmStop, setConfirmStop] = useState<string | null>(null);
  const [settingsDraft, setSettingsDraft] = useState<Partial<LiveWatchSettings>>({});

  function token(): string {
    const session = getAdminSession();
    if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
    return session.token;
  }

  async function load() {
    try {
      const d = await adminFetchLiveWatch(token());
      setData(d);
      setSettingsDraft(d.settings);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load Live Watch.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function handleKill(id: string) {
    setError(''); setMessage(''); setBusy(true);
    try {
      await adminStopLiveWatch(token(), id);
      setConfirmStop(null);
      setMessage('Watch stopped and credits settled.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not stop the watch.');
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveSettings() {
    setError(''); setMessage(''); setBusy(true);
    try {
      const saved = await adminUpdateLiveWatchSettings(token(), settingsDraft);
      setSettingsDraft(saved);
      setMessage('Settings saved.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save settings.');
    } finally {
      setBusy(false);
    }
  }

  const num = (key: keyof LiveWatchSettings, label: string, min?: number) => (
    <label className="block text-sm">
      <span className="font-semibold">{label}</span>
      <input
        type="number" min={min} value={settingsDraft[key] ?? ''}
        onChange={(e) => setSettingsDraft((d) => ({ ...d, [key]: Number(e.target.value) }))}
        className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-sm"
      />
    </label>
  );

  return (
    <AdminShell active="live-watch" title="Live Watch" description="Live (8B): chat polling, spike detection, rolling-buffer cutting. Cuts land as draft Shorts; the buffer is deleted when a watch ends.">
      <main className="mx-auto max-w-4xl px-4 py-8">
        <p className="mt-1 text-sm text-zinc-400">
          {data && !data.feature_id && 'The beta feature live_watch does not exist yet — create it on the beta-features page (OFF by default).'}
          {data && data.feature_id && 'Beta feature live_watch exists.'}
        </p>
        {error && <p className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-sm text-red-300">{error}</p>}
        {message && <p className="mt-4 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-sm text-emerald-300">{message}</p>}
        {data === null ? (
          <p className="mt-6 text-sm text-zinc-400">Loading…</p>
        ) : (
          <>
            <div className="card mt-6">
              <h2 className="font-semibold">Quota ledger (today, Pacific)</h2>
              <p className="mt-1 text-sm">
                {data.quota.total_units} / {data.settings.quota_daily_limit} units used — polling stops at {data.quota_stop_at} (90%).
              </p>
              <p className="text-sm text-zinc-400">
                {Object.entries(data.quota.by_method).map(([m, u]) => `${m}: ${u}`).join(' • ') || 'No calls yet today.'}
                {' '}Active watches: {data.active_count}.
              </p>
              <p className="mt-1 text-xs text-zinc-500">This ledger is a local estimate — Google Cloud Console is the truth.</p>
            </div>
            <div className="card mt-6">
              <h2 className="font-semibold">Sessions</h2>
              {data.sessions.length === 0 ? (
                <p className="mt-2 text-sm text-zinc-400">No Live Watch sessions yet.</p>
              ) : (
                <ul className="mt-2 space-y-3">
                  {data.sessions.map((s) => (
                    <li key={s.id} className="rounded-lg border border-zinc-700 px-3 py-2 text-sm">
                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <p className="font-semibold">{s.channel_title || s.video_id} <span className="text-zinc-400">({s.user_email})</span></p>
                          <p className="text-xs text-zinc-400">
                            {s.status} • {s.mode} • quota {s.quota_used} units • {s.minutes_watched} min watched • {s.moments.length} moment(s)
                          </p>
                        </div>
                        {s.status === 'watching' && (
                          confirmStop === s.id ? (
                            <span className="flex gap-2">
                              <button type="button" onClick={() => handleKill(s.id)} disabled={busy} className="btn-ghost text-xs">Confirm stop</button>
                              <button type="button" onClick={() => setConfirmStop(null)} className="btn-ghost text-xs">Cancel</button>
                            </span>
                          ) : (
                            <button type="button" onClick={() => setConfirmStop(s.id)} className="btn-ghost text-xs">Kill switch</button>
                          )
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div className="card mt-6">
              <h2 className="font-semibold">Settings</h2>
              <div className="mt-3 grid grid-cols-2 gap-4 md:grid-cols-3">
                {num('poll_floor_sec', 'Poll floor (sec, min 10)', 10)}
                {num('detect_every_sec', 'Detect every (sec)', 10)}
                {num('spike_multiplier', 'Spike multiplier (× baseline)')}
                {num('spike_min_per_10s', 'Spike minimum (msgs / 10 s)', 1)}
                {num('baseline_window_sec', 'Baseline window (sec)')}
                {num('dedup_window_sec', 'De-dup window (sec)')}
                {num('max_concurrent', 'Max concurrent watches', 1)}
                {num('max_per_user', 'Max watches per user', 1)}
                {num('max_hours_per_session', 'Max hours per session', 1)}
                {num('max_moments_auto_cut', 'Max moments auto-cut / session', 0)}
                {num('auto_publish_cap', 'Auto-publish cap / session', 0)}
                {num('hold_minutes', 'Credit hold (min) at start', 1)}
              </div>
              <button type="button" onClick={handleSaveSettings} disabled={busy} className="btn-primary mt-4">
                {busy ? 'Saving…' : 'Save settings'}
              </button>
            </div>
          </>
        )}
      </main>
    </AdminShell>
  );
}

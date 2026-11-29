'use client';
import { useEffect, useRef, useState } from 'react';
import {
  LIVE_WATCH_WARNING, fetchLiveWatchSessions, startLiveWatch, fetchLiveWatchSession,
  stopLiveWatch, dismissLiveWatchMoment, cutLiveWatchMoment, fetchMediaBlob, ApiError,
  type LiveWatchSession,
} from '@/lib/api';

/** Dashboard — Live Watch (Phase 8A watch + 8B live cutter). Paste any
 *  live YouTube link; the server watches the live chat, records
 *  moments, and cuts Shorts live from a ~3-minute rolling buffer.
 *  A moment shows its real cut state (candidate / cutting / cut /
 *  footage-gone); a cut Short previews here and lives as a normal
 *  clip on the session's project. Everything shown comes from the
 *  server; nothing here is invented. */
function fmtElapsed(startedAt: string): string {
  const s = Math.max(0, Math.floor((Date.now() - new Date(startedAt).getTime()) / 1000));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}` : `${m}:${String(sec).padStart(2, '0')}`;
}

function fmtStreamTime(t: number): string {
  const m = Math.floor(t / 60);
  const s = Math.floor(t % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

export default function LiveWatchPage() {
  const [sessions, setSessions] = useState<LiveWatchSession[] | null>(null);
  const [active, setActive] = useState<LiveWatchSession | null>(null);
  const [error, setError] = useState('');
  const [noAccess, setNoAccess] = useState('');
  const [url, setUrl] = useState('');
  const [mode, setMode] = useState('manual');
  const [autoPublish, setAutoPublish] = useState(false);
  const [clipSec, setClipSec] = useState(60);
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [cutNote, setCutNote] = useState('');
  const [now, setNow] = useState(Date.now());
  const [previewUrls, setPreviewUrls] = useState<Record<string, string>>({});
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  async function load() {
    try {
      const data = await fetchLiveWatchSessions();
      setSessions(data.sessions);
      const running = data.sessions.find((s) => s.status === 'watching') ?? null;
      setActive(running);
      setNoAccess('');
    } catch (e) {
      if (e instanceof ApiError && (e.status === 403 || e.status === 422)) {
        setNoAccess(e.message || 'Live Watch is not on your plan yet.');
        setSessions([]);
      } else {
        setError(e instanceof Error ? e.message : 'Could not load Live Watch.');
      }
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {
    if (!active) return;
    pollRef.current = setInterval(async () => {
      try {
        const s = await fetchLiveWatchSession(active.id);
        setActive(s);
        setSessions((prev) => prev?.map((x) => (x.id === s.id ? s : x)) ?? null);
      } catch { /* keep the last snapshot; the next poll retries */ }
    }, 10000);
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, [active?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  async function handleStart() {
    setError(''); setNoAccess(''); setBusy(true);
    try {
      const s = await startLiveWatch({
        live_url: url.trim(), mode, auto_publish: autoPublish,
        clip_sec: clipSec, latency_offset_sec: 20, acknowledged: ack,
      });
      setActive(s);
      await load();
    } catch (e) {
      if (e instanceof ApiError && (e.status === 403 || e.status === 422)) {
        setNoAccess(e.message);
      } else {
        setError(e instanceof Error ? e.message : 'Could not start the watch.');
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleStop() {
    if (!active) return;
    setBusy(true);
    try {
      await stopLiveWatch(active.id);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not stop the watch.');
    } finally {
      setBusy(false);
    }
  }

  async function handleDismiss(momentId: string) {
    if (!active) return;
    try {
      const s = await dismissLiveWatchMoment(active.id, momentId);
      setActive(s);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not dismiss the moment.');
    }
  }

  async function handleCut(momentId: string) {
    if (!active) return;
    setCutNote('');
    try {
      const s = await cutLiveWatchMoment(active.id, momentId);
      setCutNote(s.detail || 'Cutting — the Short will appear here when the render finishes.');
      const fresh = await fetchLiveWatchSession(active.id);
      setActive(fresh);
    } catch (e) {
      // A cut tapped after its footage was pruned answers honestly:
      // "Footage gone — missed live".
      setCutNote(e instanceof Error ? e.message : 'Could not cut this moment.');
    }
  }

  // Cut previews load as blob URLs (a <video> cannot send the auth
  // header) — same pattern as the project clips page.
  useEffect(() => {
    if (!active) return;
    let alive = true;
    active.moments.forEach((m) => {
      if (m.status !== 'cut' || !m.clip_id || previewUrls[m.clip_id]) return;
      fetchMediaBlob(`/api/clips/${m.clip_id}/download`)
        .then((url) => { if (alive) setPreviewUrls((prev) => ({ ...prev, [m.clip_id as string]: url })); })
        .catch(() => {});
    });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active?.moments]);

  const _tick = now; // re-render the elapsed clock every second

  return (
    <main className="mx-auto max-w-3xl px-4 py-6">
      <h1 className="page-title">Live Watch <span className="ml-1 rounded bg-amber-500/20 px-2 py-0.5 text-xs font-semibold text-amber-300">Beta</span></h1>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Watch a live YouTube stream as it happens and catch the moments worth a Short.
        Clips are cut live from a short rolling buffer and a moment missed live is gone — there is no rewind.
      </p>
      {error && <p className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-sm text-red-300">{error}</p>}
      {noAccess && (
        <div className="surface mt-6 p-5">
          <p className="text-sm font-semibold">Live Watch is not on your plan yet</p>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">{noAccess} Live Watch is included with Studio Pro and Business, once an admin enables the beta for your account.</p>
        </div>
      )}
      {!noAccess && !active && (
        <div className="surface mt-6 p-5">
          <label className="field-label" htmlFor="live-url">Live stream link</label>
          <input
            id="live-url" type="text" value={url} onChange={(e) => setUrl(e.target.value)}
            placeholder="https://www.youtube.com/watch?v=…"
            className="field mt-2"
          />
          <p className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">{LIVE_WATCH_WARNING}</p>
          <label className="mt-3 flex items-start gap-2 text-sm">
            <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} className="mt-0.5 accent-[var(--ss-accent)]" />
            <span>I understand — I will only post clips I have the right to use.</span>
          </label>
          <div className="mt-4 grid grid-cols-2 gap-4">
            <div>
              <label className="field-label" htmlFor="mode">Cut mode</label>
              <select id="mode" value={mode} onChange={(e) => setMode(e.target.value)} className="field mt-2">
                <option value="manual">Manual (default)</option>
                <option value="auto_cut">Auto-cut</option>
              </select>
            </div>
            <div>
              <label className="field-label" htmlFor="clip">Clip length</label>
              <select id="clip" value={clipSec} onChange={(e) => setClipSec(Number(e.target.value))} className="field mt-2">
                {[15, 30, 60, 90, 120, 180].map((s) => <option key={s} value={s}>{s} seconds</option>)}
              </select>
            </div>
          </div>
          <button type="button" onClick={handleStart} disabled={busy || !url.trim() || !ack} className="btn-brand mt-5">
            {busy ? 'Starting…' : 'Start watching'}
          </button>
          {mode === 'auto_cut' && (
            <label className="mt-3 flex items-start gap-2 text-sm">
              <input type="checkbox" checked={autoPublish} onChange={(e) => setAutoPublish(e.target.checked)} className="mt-0.5 accent-[var(--ss-accent)]" />
              <span>Auto-publish cuts to my YouTube channel (private). Only applies when this stream is on my connected channel — other people&apos;s streams stay drafts-only. Max 3 per watch.</span>
            </label>
          )}
          <p className="mt-2 text-xs text-[var(--ss-faint)]">Drafts only for other people&apos;s streams. Cuts render as normal Shorts — preview, download and publish from the session&apos;s project clips.</p>
        </div>
      )}
      {!noAccess && active && (
        <div className="surface mt-6 p-5">
          <div className="flex items-center justify-between">
            <div>
              <p className="font-semibold">{active.channel_title || active.video_id}</p>
              <p className="text-sm text-[var(--ss-muted)]">Watching • {fmtElapsed(active.started_at)} elapsed</p>
            </div>
            <button type="button" onClick={handleStop} disabled={busy} className="btn-outline text-sm">Stop</button>
          </div>
          <div className="mt-4 grid grid-cols-3 gap-3 text-center text-sm">
            <div className="rounded-lg bg-[var(--ss-raised)] px-2 py-3"><p className="text-lg font-bold">{active.chat_rate_last_10s}</p><p className="text-xs text-[var(--ss-muted)]">chat / 10 s</p></div>
            <div className="rounded-lg bg-[var(--ss-raised)] px-2 py-3"><p className="text-lg font-bold">{active.quota_used}</p><p className="text-xs text-[var(--ss-muted)]">YouTube units used</p></div>
            <div className="rounded-lg bg-[var(--ss-raised)] px-2 py-3"><p className="text-lg font-bold">{active.credits_held ?? active.minutes_watched}</p><p className="text-xs text-[var(--ss-muted)]">watch minutes held</p></div>
          </div>
          <h2 className="mt-6 font-semibold">Moments</h2>
          {cutNote && <p className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">{cutNote}</p>}
          {active.auto_publish ? (
            <p className="mt-2 text-sm text-emerald-300">Auto-publish is on — up to 3 Shorts publish automatically to your channel ({active.auto_published} published).</p>
          ) : active.auto_publish_forced_off ? (
            <p className="mt-2 text-sm text-[var(--ss-muted)]">{active.auto_publish_note || 'Drafts only — auto-publish is off for this stream.'}</p>
          ) : (
            <p className="mt-2 text-sm text-[var(--ss-muted)]">Drafts only — cuts are not published automatically.</p>
          )}
          {active.capture_status === 'unavailable' && (
            <p className="mt-2 text-sm text-amber-200">Capture is unavailable for this watch — moments are recorded, but there is no footage to cut from.</p>
          )}
          {active.moments.length === 0 ? (
            <p className="mt-2 text-sm text-[var(--ss-muted)]">No spikes yet — still watching.</p>
          ) : (
            <ul className="mt-2 space-y-3">
              {active.moments.filter((m) => m.status !== 'dismissed').map((m) => (
                <li key={m.id} className="rounded-lg border border-[var(--ss-line-strong)] px-3 py-2">
                  <p className="text-sm font-semibold">{fmtStreamTime(m.stream_time)} — {m.title}</p>
                  <p className="text-xs text-[var(--ss-muted)]">
                    {m.reason}
                    {m.status === 'chat_only' ? ' • chat only' : ''}
                    {m.status === 'cutting' ? ' • cutting…' : ''}
                    {m.status === 'cut' ? ' • cut' : ''}
                    {m.status === 'footage_gone' ? ' • footage gone — missed live' : ''}
                  </p>
                  {m.cut_error && <p className="mt-1 text-xs text-amber-200">{m.cut_error}</p>}
                  {m.auto_published && m.youtube_url && (
                    <p className="mt-1 text-xs text-emerald-300">Published to YouTube — <a href={m.youtube_url} target="_blank" rel="noreferrer" className="underline">watch the Short</a></p>
                  )}
                  {m.auto_publish_note && <p className="mt-1 text-xs text-[var(--ss-muted)]">{m.auto_publish_note}</p>}
                  {m.auto_publish_error && <p className="mt-1 text-xs text-amber-200">Auto-publish failed: {m.auto_publish_error} — the Short is still saved as a draft.</p>}
                  {m.status === 'cut' && m.clip_id && previewUrls[m.clip_id] && (
                    <video
                      src={previewUrls[m.clip_id]} controls playsInline preload="metadata"
                      className="mt-2 h-44 w-24 rounded-lg bg-black object-cover"
                    />
                  )}
                  {m.status === 'cut' && m.clip_id && !previewUrls[m.clip_id] && (
                    <p className="mt-2 text-xs text-[var(--ss-muted)]">Cut Short ready — preview loading…</p>
                  )}
                  <div className="mt-2 flex gap-2">
                    {(m.status === 'candidate' || m.status === 'chat_only') && active.status === 'watching' && (
                      <button type="button" onClick={() => handleCut(m.id)} className="btn-outline text-xs">Cut Short</button>
                    )}
                    {m.status === 'cutting' && (
                      <span className="text-xs text-[var(--ss-muted)]">Cutting…</span>
                    )}
                    {m.status === 'footage_gone' && (
                      <span className="text-xs text-[var(--ss-muted)]">Footage gone — missed live</span>
                    )}
                    <button type="button" onClick={() => handleDismiss(m.id)} className="btn-outline text-xs">Dismiss</button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {!noAccess && sessions && sessions.length > 0 && (
        <div className="mt-8">
          <h2 className="font-semibold">Past watches</h2>
          <ul className="mt-2 space-y-2">
            {sessions.filter((s) => s.status !== 'watching').map((s) => (
              <li key={s.id} className="surface flex items-center justify-between text-sm">
                <span>{s.channel_title || s.video_id}</span>
                <span className="text-[var(--ss-muted)]">{s.status} • {s.moments.length} moment(s) • {s.minutes_watched} min</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {void _tick}
    </main>
  );
}

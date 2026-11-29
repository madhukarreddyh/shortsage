'use client';
import { useCallback, useEffect, useState } from 'react';
import LiveProgress from './LiveProgress';
import {
  acceptProjectLibrary, addClipLibraryItem, addProjectLibraryItem, applyClipLibrary,
  applyProjectLibrary, discardProjectLibrary, fetchClipLibrary, fetchJobProgress,
  fetchMediaBlob, fetchMediaLibrary, fetchMediaLibraryStatus, fetchProjectLibrary,
  removeClipLibraryItem, removeProjectLibraryItem, undoClipLibrary,
  type JobProgress, type LibraryItem, type LibraryRecord,
} from '@/lib/api';

/** Media library — free music, sound effects and motion graphics
 *  (docs/media-library-spec.md). One box works for a clip and for
 *  a whole video: browse + search + preview + add, the added items
 *  listed with Remove, then Apply. Applying is non-destructive —
 *  a clip gets a NEW clip record (Undo deletes it), a project gets
 *  ONE master file (Keep / Discard). The original is never touched.
 *  A library apply never re-transcribes and never charges
 *  processing minutes. Every item shows its licence and source in
 *  plain words. No AI provider names anywhere in this UI.
 */
export default function MediaLibraryBox({
  scope, scopeId, durationSec, title, flags, onApplied,
}: {
  scope: 'clip' | 'project';
  scopeId: string;
  durationSec: number;
  title: string;
  flags?: { media_library?: boolean } | null;
  onApplied?: () => Promise<void> | void;
}) {
  const [record, setRecord] = useState<LibraryRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [browseLoading, setBrowseLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState<'all' | 'music' | 'sfx' | 'motion'>('all');
  const [live, setLive] = useState(false);
  const [liveAvailable, setLiveAvailable] = useState(false);
  const [addingId, setAddingId] = useState('');
  const [addVolume, setAddVolume] = useState(0.2);
  const [addStart, setAddStart] = useState(0);
  const [addDuration, setAddDuration] = useState(0);
  const [addPosition, setAddPosition] = useState<'bottom' | 'top' | 'full'>('bottom');
  const [applyJob, setApplyJob] = useState<JobProgress | null>(null);
  const [applyNotified, setApplyNotified] = useState(false);
  const [masterUrl, setMasterUrl] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const flagOn = flags?.media_library !== false;
  const isEmpty = !record?.music && (record?.sfx?.length ?? 0) === 0 && (record?.overlays?.length ?? 0) === 0;

  const loadRecord = useCallback(async () => {
    if (!flagOn) { setLoading(false); return; }
    setLoading(true); setLoadError('');
    try {
      const res = scope === 'clip' ? await fetchClipLibrary(scopeId) : await fetchProjectLibrary(scopeId);
      setRecord(res.library);
      if (scope === 'project' && res.library.has_master && res.library.video_url) {
        try { setMasterUrl(await fetchMediaBlob(res.library.video_url)); } catch { setMasterUrl(''); }
      }
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : 'Could not load the media library.');
    }
    setLoading(false);
  }, [scope, scopeId, flagOn]);

  useEffect(() => { loadRecord(); }, [loadRecord]);

  const browse = useCallback(async () => {
    if (!flagOn) { setItems([]); return; }
    setBrowseLoading(true);
    try {
      const res = await fetchMediaLibrary(query, kind === 'all' ? '' : kind, '', live && kind === 'motion');
      setItems(res.items);
    } catch { setItems([]); }
    setBrowseLoading(false);
  }, [query, kind, live, flagOn]);

  useEffect(() => { browse(); }, [browse]);
  useEffect(() => {
    fetchMediaLibraryStatus().then((s) => setLiveAvailable(s.pixabay_configured)).catch(() => setLiveAvailable(false));
  }, []);

  // Poll the apply job until it finishes, then reload the record
  // (the worker stores the new clip id / master there) and the parent.
  useEffect(() => {
    if (!applyJob || ['done', 'failed', 'cancelled'].includes(applyJob.status)) return;
    const t = setInterval(async () => {
      try {
        const j = await fetchJobProgress(applyJob.id);
        setApplyJob(j);
        if (j.status === 'done' && !applyNotified) {
          setApplyNotified(true);
          await loadRecord();
          if (onApplied) await onApplied();
          setMessage(j.message ?? (scope === 'clip'
            ? 'Library applied — the new clip is in the list below. The original is untouched.'
            : 'Library version ready — preview it below, then keep it or discard it. The original is untouched.'));
        } else if (j.status === 'failed') {
          setError(j.error ? `Applying the library failed: ${j.error}` : 'Applying the library failed — the original is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [applyJob, applyNotified, loadRecord, onApplied, scope]);

  function openAdd(item: LibraryItem) {
    setAddingId(item.id);
    setAddVolume(item.kind === 'music' ? 0.2 : 0.8);
    setAddStart(0);
    setAddDuration(Math.min(durationSec, item.duration_sec ?? durationSec));
    setAddPosition(item.position ?? 'bottom');
    setMessage(''); setError('');
  }

  async function confirmAdd(item: LibraryItem) {
    setBusy(true); setMessage(''); setError('');
    const body: { kind: string; item_id?: string; style?: string; position?: string; start_sec?: number; duration_sec?: number; volume?: number } = { kind: item.kind };
    if (item.kind === 'music') {
      body.item_id = item.id; body.volume = addVolume;
    } else if (item.kind === 'sfx') {
      body.item_id = item.id; body.start_sec = addStart; body.volume = addVolume;
    } else {
      if (item.style) body.style = item.style;
      else body.item_id = item.id;
      body.position = addPosition; body.start_sec = addStart; body.duration_sec = addDuration;
    }
    try {
      const res = scope === 'clip' ? await addClipLibraryItem(scopeId, body) : await addProjectLibraryItem(scopeId, body);
      setRecord(res.library);
      setMessage(res.library.message ?? 'Added to the library for this clip.');
      setAddingId('');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not add that item.'); }
    setBusy(false);
  }

  async function removeEntry(entryId: string) {
    setBusy(true); setMessage(''); setError('');
    try {
      const res = scope === 'clip' ? await removeClipLibraryItem(scopeId, entryId) : await removeProjectLibraryItem(scopeId, entryId);
      setRecord(res.library);
      setMessage('Removed — the original is unchanged.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not remove that item.'); }
    setBusy(false);
  }

  async function startApply() {
    setApplyNotified(false);
    setBusy(true); setMessage(''); setError('');
    try {
      const res = scope === 'clip' ? await applyClipLibrary(scopeId) : await applyProjectLibrary(scopeId);
      setApplyJob(await fetchJobProgress(res.job_id));
      setMessage('Applying the library — the original is never touched.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start the library apply.'); }
    setBusy(false);
  }

  async function undoApplied() {
    if (!record?.applied_clip_id) return;
    setBusy(true); setMessage(''); setError('');
    try {
      await undoClipLibrary(record.applied_clip_id);
      await loadRecord();
      if (onApplied) await onApplied();
      setMessage('Library version removed — the original clip is back.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not undo the library version.'); }
    setBusy(false);
  }

  async function acceptMaster() {
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await acceptProjectLibrary(scopeId);
      setRecord(res.library);
      setMessage('Library version kept.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not keep the library version.'); }
    setBusy(false);
  }

  async function discardMaster() {
    setBusy(true); setMessage(''); setError('');
    try {
      await discardProjectLibrary(scopeId);
      setMasterUrl('');
      await loadRecord();
      setMessage('Library version discarded — the original video is unchanged.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not discard the library version.'); }
    setBusy(false);
  }

  const applying = applyJob != null && !['done', 'failed', 'cancelled'].includes(applyJob.status);
  const kindLabel = kind === 'all' ? 'All' : kind === 'music' ? 'Music' : kind === 'sfx' ? 'Sound effects' : 'Motion graphics';

  function itemPreview(item: LibraryItem) {
    if (item.kind === 'motion' && item.preview_url) {
      return (
        <video src={item.preview_url} muted loop playsInline preload="metadata" className="aspect-video w-full rounded-lg bg-black object-cover" />
      );
    }
    if ((item.kind === 'music' || item.kind === 'sfx') && item.preview_url) {
      return (
        // eslint-disable-next-line jsx-a11y/media-has-caption
        <audio controls preload="none" src={item.preview_url} className="w-full" />
      );
    }
    return (
      <p className="rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-3 text-xs text-[var(--ss-muted)]">
        {item.description} Position: {item.position ?? 'bottom'}. It fades in and out inside the time you pick.
      </p>
    );
  }

  return (
    <div>
      <h3 className="text-base font-semibold">Media library — “{title}”</h3>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Add free background music, sound effects and motion graphics to {scope === 'clip' ? 'this clip' : 'the whole video'}.
        Everything here is free to use in published videos. Adding only saves it to the list — nothing is rendered until you
        press “Apply library”. The original is never touched.
      </p>
      {loading ? (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">Loading the media library…</p>
      ) : loadError ? (
        <p role="alert" className="mt-3 text-sm text-red-300">{loadError}</p>
      ) : (
        <>
          {!flagOn && (
            <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              The media library is temporarily turned off by the admin. Try again later.
            </p>
          )}

          {/* Added items */}
          {!isEmpty && (
            <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-3">
              <p className="text-sm font-medium">Added to {scope === 'clip' ? 'this clip' : 'the whole video'}</p>
              <ul className="mt-2 space-y-2 text-sm">
                {record?.music && (
                  <li className="flex flex-wrap items-center gap-2">
                    <span>Music: “{record.music.title}” (volume {record.music.volume ?? 0.2})</span>
                    <button className="btn-outline" onClick={() => removeEntry('music')} disabled={!flagOn || busy}>Remove</button>
                  </li>
                )}
                {(record?.sfx ?? []).map((e) => (
                  <li key={e.entry_id ?? e.id} className="flex flex-wrap items-center gap-2">
                    <span>Sound: “{e.title}” at {e.start_sec ?? 0}s (volume {e.volume ?? 0.8})</span>
                    <button className="btn-outline" onClick={() => removeEntry(e.entry_id ?? e.id)} disabled={!flagOn || busy}>Remove</button>
                  </li>
                ))}
                {(record?.overlays ?? []).map((e) => (
                  <li key={e.entry_id ?? e.id} className="flex flex-wrap items-center gap-2">
                    <span>Overlay: “{e.title}” — {e.position}, {e.start_sec ?? 0}s for {e.duration_sec ?? durationSec}s</span>
                    <button className="btn-outline" onClick={() => removeEntry(e.entry_id ?? e.id)} disabled={!flagOn || busy}>Remove</button>
                  </li>
                ))}
              </ul>
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <button className="btn-brand justify-center" onClick={startApply} disabled={!flagOn || applying || busy}>
                  {applying ? 'Applying…' : 'Apply library'}
                </button>
                {scope === 'clip' && record?.applied_clip_id && (
                  <button className="btn-outline justify-center" onClick={undoApplied} disabled={!flagOn || busy}>
                    Undo library version
                  </button>
                )}
              </div>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">
                Applying {scope === 'clip' ? 'makes a new clip — the original stays in the list' : 'makes one library version of the whole video'}.
                No re-transcribe, no processing minutes charged.
              </p>
            </div>
          )}

          {applyJob && !['done', 'failed', 'cancelled'].includes(applyJob.status) && (
            <div className="mt-4"><LiveProgress jobId={applyJob.id} /></div>
          )}

          {/* Project master preview + keep / discard */}
          {scope === 'project' && record?.has_master && masterUrl && (
            <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-3">
              <p className="text-sm font-medium">Library version {record.status === 'accepted' ? '(kept)' : '(preview — not kept yet)'}</p>
              <video src={masterUrl} controls preload="metadata" className="mt-2 max-h-80 w-full rounded-lg bg-black" />
              <div className="mt-3 flex flex-wrap gap-2">
                {record.status !== 'accepted' && (
                  <button className="btn-brand justify-center" onClick={acceptMaster} disabled={!flagOn || busy}>Keep this version</button>
                )}
                <button className="btn-outline justify-center" onClick={discardMaster} disabled={!flagOn || busy}>Discard</button>
              </div>
            </div>
          )}

          {/* Browse */}
          <div className="mt-4">
            <div className="flex flex-wrap items-center gap-2">
              <input
                className="input min-w-40 flex-1"
                type="search"
                placeholder="Search music, sounds and motion graphics…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                disabled={!flagOn}
              />
              <select
                className="input"
                value={kind}
                onChange={(e) => setKind(e.target.value as 'all' | 'music' | 'sfx' | 'motion')}
                disabled={!flagOn}
                aria-label="Kind"
              >
                <option value="all">All</option>
                <option value="music">Music</option>
                <option value="sfx">Sound effects</option>
                <option value="motion">Motion graphics</option>
              </select>
              {kind === 'motion' && (
                <label className="flex cursor-pointer items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={live}
                    disabled={!liveAvailable || !flagOn}
                    onChange={(e) => setLive(e.target.checked)}
                  />
                  Stock animation search
                </label>
              )}
            </div>
            {kind === 'motion' && !liveAvailable && (
              <p className="mt-2 text-xs text-[var(--ss-muted)]">
                Stock animation search needs a Pixabay API key (free) — without one, the nine built-in overlays below are the whole motion library.
              </p>
            )}
            {browseLoading ? (
              <p className="mt-3 text-sm text-[var(--ss-muted)]">Searching the library…</p>
            ) : items.length === 0 ? (
              <p className="mt-3 text-sm text-[var(--ss-muted)]">Nothing in the library matches “{query || kindLabel}”.</p>
            ) : (
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                {items.map((item) => (
                  <div key={item.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                    <p className="text-sm font-medium">{item.title}</p>
                    <p className="text-xs text-[var(--ss-muted)]">
                      {item.kind === 'music' ? 'Music' : item.kind === 'sfx' ? 'Sound effect' : 'Motion graphic'}
                      {item.duration_sec ? ` · ${item.duration_sec}s` : ''}
                    </p>
                    <div className="mt-2">{itemPreview(item)}</div>
                    <p className="mt-2 text-xs text-[var(--ss-muted)]">{item.credit} · {item.source}</p>
                    <p className="mt-1 text-xs text-[var(--ss-faint)]">{item.licence}</p>
                    {item.page_url && (
                      <a className="mt-1 inline-block text-xs underline" href={item.page_url} target="_blank" rel="noreferrer">
                        View on {item.source}
                      </a>
                    )}
                    {addingId === item.id ? (
                      <div className="mt-3 space-y-2 rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                        {item.kind !== 'motion' && (
                          <label className="flex items-center gap-2">
                            Volume
                            <input
                              type="range" min={item.kind === 'music' ? 0.05 : 0.1} max={item.kind === 'music' ? 0.5 : 1} step={0.05}
                              value={addVolume} onChange={(e) => setAddVolume(parseFloat(e.target.value))}
                            />
                            <span>{addVolume.toFixed(2)}</span>
                          </label>
                        )}
                        {item.kind === 'sfx' && (
                          <label className="flex items-center gap-2">
                            Start at (seconds)
                            <input
                              type="number" min={0} max={Math.max(0, durationSec - 0.1)} step={0.1}
                              value={addStart} onChange={(e) => setAddStart(parseFloat(e.target.value) || 0)}
                              className="input w-24"
                            />
                          </label>
                        )}
                        {item.kind === 'motion' && (
                          <>
                            <label className="flex items-center gap-2">
                              Position
                              <select className="input" value={addPosition} onChange={(e) => setAddPosition(e.target.value as 'bottom' | 'top' | 'full')}>
                                <option value="bottom">Bottom</option>
                                <option value="top">Top</option>
                                <option value="full">Full frame</option>
                              </select>
                            </label>
                            <label className="flex items-center gap-2">
                              Start at (seconds)
                              <input
                                type="number" min={0} max={Math.max(0, durationSec - 0.1)} step={0.1}
                                value={addStart} onChange={(e) => setAddStart(parseFloat(e.target.value) || 0)}
                                className="input w-24"
                              />
                            </label>
                            <label className="flex items-center gap-2">
                              Show for (seconds)
                              <input
                                type="number" min={0.5} max={durationSec} step={0.5}
                                value={addDuration} onChange={(e) => setAddDuration(parseFloat(e.target.value) || 0)}
                                className="input w-24"
                              />
                            </label>
                          </>
                        )}
                        <div className="flex gap-2">
                          <button className="btn-brand justify-center" onClick={() => confirmAdd(item)} disabled={!flagOn || busy}>Add</button>
                          <button className="btn-outline justify-center" onClick={() => setAddingId('')} disabled={busy}>Cancel</button>
                        </div>
                      </div>
                    ) : (
                      <button className="btn-outline mt-3 justify-center" onClick={() => openAdd(item)} disabled={!flagOn || busy}>
                        Add to {scope === 'clip' ? 'this clip' : 'the whole video'}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
          {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
          {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
          <p className="mt-3 text-xs text-[var(--ss-faint)]">
            Music and sound effects are from Pixabay (free for commercial use, including modification, with no attribution required).
            The motion graphics are either made by ShortSage or stock animation from Pixabay under the same licence.
          </p>
        </>
      )}
    </div>
  );
}

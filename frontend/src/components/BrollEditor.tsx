'use client';
import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import LiveProgress from './LiveProgress';
import {
  brollCreditLine, chooseBrollOption, fetchBroll, fetchJobProgress,
  removeBrollSlot, renderBroll, setBrollEnabled, suggestBroll,
  type BrollRecord, type BrollSlot, type JobProgress, type Plan, type RenderedClip,
} from '@/lib/api';

/** Stock B-roll — the clip editor's B-roll section (Phase 5).
 *
 *  Studio Pro and above only (plans.broll_enabled) — the server
 *  enforces it (422 naming Studio Pro); this UI only locks the
 *  controls. B-roll is OFF by default per clip: nothing is
 *  suggested or overlaid until the user turns it on for that clip
 *  and picks options. "Suggest B-roll" asks the AI for up to 3
 *  moments (each with a keyword) and searches stock video for each
 *  — a moment with no stock result keeps the original footage and
 *  says so plainly. "Re-render with B-roll" burns the chosen stock
 *  clips into just this clip (no re-transcribe, no new AI call).
 *  Every chosen option shows its credit ("Video by {author} on
 *  Pixabay/Pexels"). Stock search and download happen server-side
 *  only — no API key ever reaches the browser.
 */
export default function BrollEditor({
  clip, plan, flags, onBrollRendered,
}: {
  clip: RenderedClip;
  plan: Plan | null;
  flags?: { broll?: boolean } | null;
  onBrollRendered?: () => Promise<void> | void;
}) {
  const [record, setRecord] = useState<BrollRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [suggestJob, setSuggestJob] = useState<JobProgress | null>(null);
  const [renderJob, setRenderJob] = useState<JobProgress | null>(null);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [renderNotified, setRenderNotified] = useState(false);
  const [choosingSlot, setChoosingSlot] = useState('');

  const canBroll = plan?.broll_enabled ?? false;
  const flagOn = flags?.broll !== false;
  const enabled = record?.enabled ?? false;
  const slots = record?.slots ?? [];
  const chosenCount = slots.filter((s) => s.status === 'chosen').length;

  const loadAll = useCallback(async () => {
    setLoading(true); setLoadError('');
    try {
      setRecord(await fetchBroll(clip.id));
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : 'Could not load the B-roll settings.');
    }
    setLoading(false);
  }, [clip.id]);

  useEffect(() => { loadAll(); }, [loadAll]);

  // Poll the suggestion job until it finishes, then reload the record.
  useEffect(() => {
    if (!suggestJob || ['done', 'failed', 'cancelled'].includes(suggestJob.status)) return;
    const t = setInterval(async () => {
      try {
        const j = await fetchJobProgress(suggestJob.id);
        setSuggestJob(j);
        if (j.status === 'done') {
          setRecord(await fetchBroll(clip.id));
          setMessage(j.message ?? 'B-roll suggestions ready — pick a stock video for each moment.');
        } else if (j.status === 'failed') {
          setError(j.error ? `B-roll suggestions failed: ${j.error}` : 'B-roll suggestions failed — nothing was saved.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [suggestJob, clip.id]);

  // Poll the B-roll re-render until it finishes, then reload the clip list.
  useEffect(() => {
    if (!renderJob || ['done', 'failed', 'cancelled'].includes(renderJob.status)) return;
    const t = setInterval(async () => {
      try {
        const j = await fetchJobProgress(renderJob.id);
        setRenderJob(j);
        if (j.status === 'done' && !renderNotified) {
          setRenderNotified(true);
          if (onBrollRendered) await onBrollRendered();
          setMessage(j.message ?? 'Re-rendered with the chosen B-roll — the clip above is the new version.');
        } else if (j.status === 'failed') {
          setError(j.error ? `Re-render failed: ${j.error}` : 'Re-render failed — the original clip is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [renderJob, renderNotified, onBrollRendered]);

  async function toggleEnabled(next: boolean) {
    setBusy(true); setMessage(''); setError('');
    try {
      const rec = await setBrollEnabled(clip.id, next);
      setRecord(rec);
      setMessage(next
        ? 'B-roll is on for this clip — press "Suggest B-roll" to find moments for stock inserts.'
        : 'B-roll is off for this clip — your saved moments are kept, and re-enabling restores them.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not change the B-roll setting.'); }
    setBusy(false);
  }

  async function startSuggest() {
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await suggestBroll(clip.id);
      if (res.cached && res.broll) {
        setRecord(res.broll);
        setMessage('B-roll suggestions ready from the saved copy — the captions have not changed since the last suggestion, so no AI or stock call was needed.');
      } else if (res.job) {
        setSuggestJob(res.job);
        setMessage(res.reused
          ? 'B-roll suggestions are already running — showing the live progress.'
          : 'Finding moments for stock B-roll — the AI picks the moments, then stock video is searched for each one.');
      }
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start the B-roll suggestions.'); }
    setBusy(false);
  }

  async function choose(slotId: string, optionIndex: number) {
    setChoosingSlot(slotId); setMessage(''); setError('');
    try {
      const res = await chooseBrollOption(clip.id, slotId, optionIndex);
      setRecord(res.broll);
      setMessage('Stock video picked — press "Re-render with B-roll" to burn it into the clip.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not pick that stock video.'); }
    setChoosingSlot('');
  }

  async function remove(slotId: string) {
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await removeBrollSlot(clip.id, slotId);
      setRecord(res.broll);
      setMessage('B-roll moment removed — that moment keeps the original footage.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not remove that moment.'); }
    setBusy(false);
  }

  async function startRender() {
    setRenderNotified(false);
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await renderBroll(clip.id);
      setRenderJob(res.job);
      setMessage(`Re-render queued — burning the chosen B-roll into just this clip. No re-transcribe, no new AI call.${res.estimated_minutes != null ? ` Estimated cost: ${res.estimated_minutes} minutes.` : ''}`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start the re-render.'); }
    setBusy(false);
  }

  const suggesting = suggestJob != null && !['done', 'failed', 'cancelled'].includes(suggestJob.status);
  const rendering = renderJob != null && !['done', 'failed', 'cancelled'].includes(renderJob.status);

  function optionPreview(slot: BrollSlot, optionIndex: number) {
    const opt = slot.options[optionIndex];
    if (!opt) return null;
    const isImage = /\.(jpg|jpeg|png|webp|gif)(\?|$)/i.test(opt.preview_url) || opt.provider === 'pexels';
    const selected = slot.chosen_option === optionIndex && slot.status === 'chosen';
    return (
      <button
        key={`${slot.id}-${optionIndex}`}
        type="button"
        onClick={() => choose(slot.id, optionIndex)}
        disabled={!canBroll || !flagOn || !enabled || choosingSlot === slot.id}
        className={`overflow-hidden rounded-lg border text-left ${selected ? 'border-green-500 ring-2 ring-green-500/50' : 'border-[var(--ss-line)]'}`}
        title={selected ? 'This stock video is picked for this moment.' : `Pick this stock video for ${slot.start.toFixed(1)}s – ${slot.end.toFixed(1)}s.`}
      >
        {isImage ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={opt.preview_url} alt={`Stock video option ${optionIndex + 1} for “${slot.keyword}”`} className="aspect-[9/16] w-full object-cover" />
        ) : (
          <video src={opt.preview_url} muted loop playsInline preload="metadata" className="aspect-[9/16] w-full object-cover" />
        )}
        <span className="block p-2 text-xs">
          <span className="block font-medium">{selected ? 'Picked ✓' : `Option ${optionIndex + 1}`}</span>
          <span className="block text-[var(--ss-muted)]">{brollCreditLine(opt)}</span>
          <span className="block text-[var(--ss-faint)]">{opt.width}×{opt.height} · {opt.duration_sec}s · {opt.provider === 'pexels' ? 'Pexels' : 'Pixabay'}</span>
        </span>
      </button>
    );
  }

  return (
    <div>
      <h3 className="text-base font-semibold">Stock B-roll — “{clip.title}”</h3>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Cover short moments of this clip with stock video — for example a place, an object or an action named in the
        speech. The AI picks the moments, you pick the stock video for each one, and the re-render burns them in.
        The original audio is kept untouched (stock videos are silent), and the captions stay on top.
      </p>
      {loading ? (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">Loading B-roll…</p>
      ) : loadError ? (
        <p role="alert" className="mt-3 text-sm text-red-300">{loadError}</p>
      ) : (
        <>
          {!canBroll && (
            <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              Stock B-roll needs the Studio Pro plan — your {plan?.name ?? 'current'} plan does not include it.{' '}
              <Link className="underline" href="/dashboard/upgrade">Upgrade to Studio Pro</Link> to add stock B-roll.
            </p>
          )}
          {!flagOn && (
            <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              Stock B-roll is temporarily turned off by the admin. Try again later.
            </p>
          )}
          {/* Enable toggle (OFF by default) + explicit suggest button */}
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <label className="flex cursor-pointer items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={enabled}
                disabled={!canBroll || !flagOn || busy}
                onChange={(e) => toggleEnabled(e.target.checked)}
              />
              B-roll for this clip
            </label>
            <button
              className="btn-brand justify-center"
              onClick={startSuggest}
              disabled={!canBroll || !flagOn || !enabled || suggesting || busy}
              title={!canBroll ? 'Stock B-roll needs the Studio Pro plan.' : !enabled ? 'Turn B-roll on for this clip first.' : undefined}
            >
              {suggesting ? 'Finding moments…' : 'Suggest B-roll'}
            </button>
            {enabled && slots.length > 0 && (
              <span className="text-xs text-[var(--ss-muted)]">
                {chosenCount} of {slots.filter((s) => s.status !== 'removed').length} moment(s) picked
              </span>
            )}
          </div>
          {!enabled && (
            <p className="mt-2 text-xs text-[var(--ss-muted)]">
              B-roll is off for this clip — nothing is suggested or overlaid until you turn it on.
            </p>
          )}
          {suggestJob && !['done', 'failed', 'cancelled'].includes(suggestJob.status) && (
            <div className="mt-4"><LiveProgress jobId={suggestJob.id} /></div>
          )}
          {renderJob && !['done', 'failed', 'cancelled'].includes(renderJob.status) && (
            <div className="mt-4"><LiveProgress jobId={renderJob.id} /></div>
          )}

          {/* Suggested slots */}
          {enabled && slots.length === 0 && !suggesting && (
            <p className="mt-4 text-sm text-[var(--ss-muted)]">No B-roll moments yet for this clip — press “Suggest B-roll”.</p>
          )}
          {slots.length > 0 && (
            <div className="mt-4 space-y-4">
              {slots.filter((s) => s.status !== 'removed').map((slot) => (
                <div key={slot.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <p className="text-sm font-medium">
                      “{slot.keyword}” · {slot.start.toFixed(1)}s – {slot.end.toFixed(1)}s ({slot.duration_sec.toFixed(1)}s)
                    </p>
                    {slot.status === 'chosen' && <span className="chip chip-brand">Picked</span>}
                    {slot.status === 'skipped_no_result' && <span className="chip">No stock video</span>}
                  </div>
                  {slot.status === 'skipped_no_result' && slot.skip_reason && (
                    <p role="status" className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
                      {slot.skip_reason}
                    </p>
                  )}
                  {slot.status !== 'skipped_no_result' && slot.options.length > 0 && (
                    <>
                      <div className="mt-3 grid grid-cols-3 gap-2">
                        {slot.options.map((_, i) => optionPreview(slot, i))}
                      </div>
                      {slot.status === 'chosen' && slot.chosen && (
                        <p className="mt-2 text-xs text-[var(--ss-muted)]">
                          {brollCreditLine(slot.chosen)}
                          {slot.chosen.page_url ? (
                            <> · <a className="underline" href={slot.chosen.page_url} target="_blank" rel="noreferrer">View on {slot.chosen.provider === 'pexels' ? 'Pexels' : 'Pixabay'}</a></>
                          ) : null}
                        </p>
                      )}
                    </>
                  )}
                  <div className="mt-3">
                    <button
                      className="btn-outline justify-center"
                      onClick={() => remove(slot.id)}
                      disabled={!canBroll || !flagOn || busy}
                    >
                      Remove this moment
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Re-render with the chosen B-roll */}
          {enabled && chosenCount > 0 && (
            <div className="mt-4">
              <button
                className="btn-brand justify-center"
                onClick={startRender}
                disabled={!canBroll || !flagOn || rendering || busy}
                title={!canBroll ? 'Stock B-roll needs the Studio Pro plan.' : undefined}
              >
                {rendering ? 'Re-rendering…' : `Re-render with B-roll (${chosenCount} moment${chosenCount === 1 ? '' : 's'})`}
              </button>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">
                Only the moments with a picked stock video are covered — the rest keep the original footage.
                The re-render replaces just this clip; the transcript is reused, nothing is re-transcribed and no new AI call is made.
              </p>
            </div>
          )}
          {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
          {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
          <p className="mt-3 text-xs text-[var(--ss-faint)]">
            Stock videos are free for commercial use with modification (Pixabay and Pexels). The short inserts are edited
            inside your own Short — the raw stock file is never sold or handed out. The server checks your plan on every
            B-roll action; the lock above is only a shortcut.
          </p>
        </>
      )}
    </div>
  );
}

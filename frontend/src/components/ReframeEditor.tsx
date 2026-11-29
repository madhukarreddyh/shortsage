'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import LiveProgress from './LiveProgress';
import {
  analyzeReframe, fetchJobProgress, fetchMediaBlob, fetchReframe,
  previewReframe, renderReframe, saveReframe,
  type JobProgress, type Plan, type ReframeMode, type ReframeSpec, type RenderedClip,
} from '@/lib/api';

/** Smart reframe — the clip editor's framing section (Phase 4).
 *
 *  Modes: Centre (the old behaviour, default), Face tracking,
 *  Manual (drag the crop window), Two-person (stacked windows, one
 *  per face) and Fit with blurred background (whole frame kept).
 *  Face tracking, two-person and a moving manual crop (start + end
 *  positions = keyframes) need the Studio Pro plan or above — the
 *  server enforces that (422); this UI only hides or locks the
 *  controls. A manual single centre is a static crop and is free
 *  for every plan. Copy says "face tracking" / "smart reframe" only.
 *
 *  The wide frame still comes from GET .../reframe/preview-frame
 *  (crop box drawn by the server for the SAVED spec); the draggable
 *  window and the live 9:16 preview follow the UNSAVED edits, and
 *  the still is re-fetched after every save so the two agree again.
 */
export default function ReframeEditor({
  clip, sourceWidth, sourceHeight, plan, onReframed,
}: {
  clip: RenderedClip;
  sourceWidth: number | null;
  sourceHeight: number | null;
  plan: Plan | null;
  onReframed: () => Promise<void> | void;
}) {
  const [spec, setSpec] = useState<ReframeSpec | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [mode, setMode] = useState<ReframeMode>('center');
  const [manual, setManual] = useState({ x: 0.5, y: 0.5 });
  const [panOn, setPanOn] = useState(false);
  const [panEdit, setPanEdit] = useState<'start' | 'end'>('start');
  const [startPos, setStartPos] = useState({ x: 0.5, y: 0.5 });
  const [endPos, setEndPos] = useState({ x: 0.5, y: 0.5 });
  const [twoPersonOn, setTwoPersonOn] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [frameUrl, setFrameUrl] = useState('');
  const [frameT, setFrameT] = useState(0);
  const [previewUrl, setPreviewUrl] = useState('');
  const [previewMeta, setPreviewMeta] = useState<{ width: number; height: number; duration_sec: number } | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [analyzeJob, setAnalyzeJob] = useState<JobProgress | null>(null);
  const [renderJob, setRenderJob] = useState<JobProgress | null>(null);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState(false);
  const dragRef = useRef(false);
  const frameRef = useRef<HTMLDivElement | null>(null);
  const renderNotifiedRef = useRef(false);

  // The crop window's aspect is the clip's ratio (9:16 by default).
  const ratioParts = (clip.ratio || '9:16').split(':').map((n) => Number(n) || 0);
  const ratioW = ratioParts[0] > 0 ? ratioParts[0] : 9;
  const ratioH = ratioParts[1] > 0 ? ratioParts[1] : 16;
  const targetAspect = ratioW / ratioH;
  const srcAspect = sourceWidth && sourceHeight ? sourceWidth / sourceHeight : 16 / 9;
  // Crop window as a fraction of the source frame (same math as the
  // backend's crop_dims): wide source -> window is full height.
  const cropWfrac = srcAspect > targetAspect ? targetAspect / srcAspect : 1;
  const cropHfrac = srcAspect > targetAspect ? 1 : srcAspect / targetAspect;
  const clampCentre = useCallback((x: number, y: number) => ({
    x: Math.min(1 - cropWfrac / 2, Math.max(cropWfrac / 2, x)),
    y: Math.min(1 - cropHfrac / 2, Math.max(cropHfrac / 2, y)),
  }), [cropWfrac, cropHfrac]);

  const canTrack = spec?.plan_face_tracking ?? plan?.face_tracking_enabled ?? false;
  const duration = clip.duration_sec || 0;

  function applySpec(s: ReframeSpec) {
    setSpec(s);
    setMode(s.mode);
    setManual({
      x: s.manual_center_x ?? 0.5,
      y: s.manual_center_y ?? 0.5,
    });
    const kfs = s.keyframes || [];
    if (kfs.length >= 2) {
      setPanOn(true);
      setStartPos({ x: kfs[0].center_x, y: kfs[0].center_y });
      setEndPos({ x: kfs[kfs.length - 1].center_x, y: kfs[kfs.length - 1].center_y });
    } else if (kfs.length === 1) {
      setPanOn(false);
      setStartPos({ x: kfs[0].center_x, y: kfs[0].center_y });
      setEndPos({ x: kfs[0].center_x, y: kfs[0].center_y });
    } else {
      setPanOn(false);
      setStartPos({ x: s.manual_center_x ?? 0.5, y: s.manual_center_y ?? 0.5 });
      setEndPos({ x: s.manual_center_x ?? 0.5, y: s.manual_center_y ?? 0.5 });
    }
    setTwoPersonOn(s.two_person || s.mode === 'two_person');
    setDirty(false);
  }

  const loadFrame = useCallback(async (t: number) => {
    try {
      const url = await fetchMediaBlob(`/api/clips/${clip.id}/reframe/preview-frame?t=${t}`);
      setFrameUrl((old) => { if (old) URL.revokeObjectURL(old); return url; });
    } catch { /* the still is a preview aid — the drag area still works without it */ }
  }, [clip.id]);

  const loadSpec = useCallback(async () => {
    setLoading(true); setLoadError('');
    try {
      const s = await fetchReframe(clip.id);
      applySpec(s);
    } catch (e) { setLoadError(e instanceof Error ? e.message : 'Could not load the framing.'); }
    setLoading(false);
  }, [clip.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { loadSpec(); }, [loadSpec]);
  useEffect(() => { loadFrame(frameT); }, [frameT, loadFrame]);
  useEffect(() => () => { if (frameUrl) URL.revokeObjectURL(frameUrl); }, [frameUrl]);
  useEffect(() => () => { if (previewUrl) URL.revokeObjectURL(previewUrl); }, [previewUrl]);

  // Poll the framing-analysis job until it finishes, then reload
  // the spec (keyframes + fallback + two-person suggestion live
  // there) and the still.
  useEffect(() => {
    if (!analyzeJob || ['done', 'failed', 'cancelled'].includes(analyzeJob.status)) return;
    const t = setInterval(async () => {
      try {
        const j = await fetchJobProgress(analyzeJob.id);
        setAnalyzeJob(j);
        if (j.status === 'done') {
          const s = await fetchReframe(clip.id);
          applySpec(s);
          setMessage(s.fallback
            ? `Framing analysed — ${s.fallback_reason || 'no face was found, so the crop stays centred.'}`
            : 'Framing analysed — the face was tracked through the clip. Save it, preview it, then re-render.');
          await loadFrame(0);
          setFrameT(0);
        } else if (j.status === 'failed') {
          setError(j.error ? `Framing analysis failed: ${j.error}` : 'Framing analysis failed.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [analyzeJob, clip.id, loadFrame]);

  // Poll the crop-only re-render until it finishes, then reload the
  // clip list (the clip record now carries the new framing).
  useEffect(() => {
    if (!renderJob || ['done', 'failed', 'cancelled'].includes(renderJob.status)) return;
    const t = setInterval(async () => {
      try {
        const j = await fetchJobProgress(renderJob.id);
        setRenderJob(j);
        if (j.status === 'done' && !renderNotifiedRef.current) {
          renderNotifiedRef.current = true;
          await onReframed();
          setMessage(j.message ?? 'Re-rendered with the new framing — the clip above is the new version.');
        } else if (j.status === 'failed') {
          setError(j.error ? `Re-render failed: ${j.error}` : 'Re-render failed — the original clip is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [renderJob, onReframed]);

  function setCentreFromPointer(e: React.PointerEvent<HTMLDivElement>) {
    const el = frameRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width;
    const y = (e.clientY - r.top) / r.height;
    const c = clampCentre(x, y);
    if (mode === 'manual' && panOn) {
      if (panEdit === 'start') setStartPos(c); else setEndPos(c);
    } else {
      setManual(c);
    }
    setDirty(true);
  }

  function onPointerDown(e: React.PointerEvent<HTMLDivElement>) {
    if (mode !== 'manual') return;
    dragRef.current = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    setCentreFromPointer(e);
  }

  function onPointerMove(e: React.PointerEvent<HTMLDivElement>) {
    if (!dragRef.current || mode !== 'manual') return;
    setCentreFromPointer(e);
  }

  function onPointerUp() { dragRef.current = false; }

  // The centre the drag area + live preview show right now.
  const editCentre = mode === 'manual' && panOn
    ? (panEdit === 'start' ? startPos : endPos)
    : manual;
  // Face tracking follows the keyframes: interpolate the tracked
  // centre at the shown frame time (same math as the backend's
  // centre_at). Centre mode is always 0.5.
  function centreAtKeyframes(t: number): { x: number; y: number } {
    const kfs = [...(spec?.analysis?.keyframes ?? spec?.keyframes ?? [])].sort((a, b) => a.t - b.t);
    if (kfs.length === 0) return { x: 0.5, y: 0.5 };
    if (t <= kfs[0].t) return { x: kfs[0].center_x, y: kfs[0].center_y };
    const last = kfs[kfs.length - 1];
    if (t >= last.t) return { x: last.center_x, y: last.center_y };
    for (let i = 0; i < kfs.length - 1; i++) {
      const a = kfs[i], b = kfs[i + 1];
      if (a.t <= t && t <= b.t) {
        const f = (t - a.t) / Math.max(b.t - a.t, 1e-6);
        return {
          x: a.center_x + f * (b.center_x - a.center_x),
          y: a.center_y + f * (b.center_y - a.center_y),
        };
      }
    }
    return { x: 0.5, y: 0.5 };
  }
  const displayCentre = mode === 'manual' ? editCentre
    : mode === 'face_track' ? centreAtKeyframes(frameT)
    : { x: 0.5, y: 0.5 };
  const keyframes = spec?.analysis?.keyframes ?? spec?.keyframes ?? [];
  const twoCentres = spec?.analysis?.two_person_centres
    ?? (keyframes[0]?.center_x2 != null
      ? { a: keyframes[0].center_x, b: keyframes[0].center_x2 }
      : null);
  // Two-person halves are each half the height: their window aspect
  // is twice the clip aspect (9:8 for a 9:16 clip).
  const halfTargetAspect = targetAspect * 2;
  const halfCropWfrac = srcAspect > halfTargetAspect ? halfTargetAspect / srcAspect : 1;
  const halfCropHfrac = srcAspect > halfTargetAspect ? 1 : srcAspect / halfTargetAspect;

  async function startAnalyze() {
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await analyzeReframe(clip.id);
      setAnalyzeJob(res.job);
      setMessage(res.reused
        ? 'Framing analysis is already running — showing its live progress.'
        : 'Framing analysis queued — tracking the face through the clip.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start framing analysis.'); }
    setBusy(false);
  }

  function buildSaveBody(): { mode: ReframeMode; manual_center_x: number | null; manual_center_y: number | null; keyframes: { t: number; center_x: number; center_y: number }[]; two_person: boolean } {
    if (mode === 'face_track') {
      return {
        mode: 'face_track',
        manual_center_x: null, manual_center_y: null,
        keyframes: (spec?.analysis?.keyframes ?? spec?.keyframes ?? []).map((k) => ({ t: k.t, center_x: k.center_x, center_y: k.center_y })),
        two_person: false,
      };
    }
    if (mode === 'two_person') {
      return {
        mode: 'two_person',
        manual_center_x: null, manual_center_y: null,
        keyframes: (spec?.analysis?.keyframes ?? spec?.keyframes ?? []).map((k) => ({ t: k.t, center_x: k.center_x, center_y: k.center_y, ...(k.center_x2 != null ? { center_x2: k.center_x2 } : {}) })),
        two_person: true,
      };
    }
    if (mode === 'manual') {
      return {
        mode: 'manual',
        manual_center_x: editCentre.x, manual_center_y: editCentre.y,
        keyframes: panOn && duration > 0
          ? [
            { t: 0, center_x: startPos.x, center_y: startPos.y },
            { t: duration, center_x: endPos.x, center_y: endPos.y },
          ]
          : [],
        two_person: false,
      };
    }
    return { mode, manual_center_x: null, manual_center_y: null, keyframes: [], two_person: false };
  }

  async function saveFraming() {
    if (mode === 'face_track' || mode === 'two_person') {
      const kfs = spec?.analysis?.keyframes ?? spec?.keyframes ?? [];
      if (kfs.length === 0) {
        setError('Analyse the framing first — face tracking needs the tracked keyframes from an analysis.');
        return;
      }
    }
    setSaving(true); setMessage(''); setError('');
    try {
      const saved = await saveReframe(clip.id, buildSaveBody());
      applySpec(saved);
      await loadFrame(frameT);
      setMessage(mode === 'center'
        ? 'Framing saved — centre crop. Nothing changes for this clip until you re-render.'
        : 'Framing saved — preview it below, then re-render the clip to burn it in.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not save the framing.'); }
    setSaving(false);
  }

  async function backToCentre() {
    setSaving(true); setMessage(''); setError('');
    try {
      const saved = await saveReframe(clip.id, { mode: 'center' });
      applySpec(saved);
      await loadFrame(frameT);
      setMessage('Back to centre crop — the clip frames from the middle again.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not reset the framing.'); }
    setSaving(false);
  }

  async function startPreview() {
    setPreviewBusy(true); setMessage(''); setError('');
    try {
      const res = await previewReframe(clip.id);
      const url = await fetchMediaBlob(res.preview_url);
      setPreviewUrl((old) => { if (old) URL.revokeObjectURL(old); return url; });
      setPreviewMeta({ width: res.width, height: res.height, duration_sec: res.duration_sec });
      setMessage(`Tracked preview ready — ${res.width}×${res.height}, first ${res.duration_sec}s of the clip with the saved framing.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not render the tracked preview.'); }
    setPreviewBusy(false);
  }

  async function startReframeRender() {
    renderNotifiedRef.current = false;
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await renderReframe(clip.id);
      setRenderJob(res.job);
      setMessage(`Re-render queued — cropping just this clip with the saved framing. No re-transcribe.${res.estimated_minutes != null ? ` Estimated cost: ${res.estimated_minutes} minutes.` : ''}`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start the re-render.'); }
    setBusy(false);
  }

  const modeButton = (m: ReframeMode, label: string, locked: boolean, hint: string) => (
    <button
      key={m}
      type="button"
      onClick={() => {
        if (locked) { setError(hint); return; }
        setMode(m); setDirty(true); setError('');
        if (m === 'two_person') setTwoPersonOn(true);
        if (m === 'face_track') setTwoPersonOn(false);
      }}
      disabled={locked}
      title={locked ? hint : undefined}
      className={`rounded-lg border px-3 py-2 text-sm ${mode === m ? 'border-[var(--ss-accent)] bg-brand-soft text-brand' : 'border-[var(--ss-line)] text-[var(--ss-muted)]'} ${locked ? 'cursor-not-allowed opacity-50' : ''}`}
    >
      {label}{locked ? ' · Studio Pro' : ''}
    </button>
  );

  const lockHint = 'Face tracking needs the Studio Pro plan or above — upgrade to Studio Pro to use it.';
  const analysis = spec?.analysis;

  // Crop-window overlay (positioned by centre, sized by the crop
  // fractions). The dark outside is a huge box-shadow so the window
  // itself stays transparent and draggable.
  const windowStyle = (c: { x: number; y: number }, dashed = false, wfrac = cropWfrac, hfrac = cropHfrac) => ({
    left: `${(c.x - wfrac / 2) * 100}%`,
    top: `${(c.y - hfrac / 2) * 100}%`,
    width: `${wfrac * 100}%`,
    height: `${hfrac * 100}%`,
    boxShadow: '0 0 0 9999px rgba(0,0,0,0.45)',
    borderStyle: dashed ? 'dashed' as const : 'solid' as const,
  });

  // Live 9:16 preview: the wide still, scaled so the crop window
  // fills the frame. img width/left are in % of the preview box.
  const previewImgStyle = (c: { x: number; y: number }, wfrac = cropWfrac, hfrac = cropHfrac) => ({
    position: 'absolute' as const,
    width: `${100 / wfrac}%`,
    height: `${100 / hfrac}%`,
    maxWidth: 'none' as const,
    left: `${-((c.x - wfrac / 2) / wfrac) * 100}%`,
    top: `${-((c.y - hfrac / 2) / hfrac) * 100}%`,
  });

  return (
    <div>
      <h3 className="text-base font-semibold">Reframe — “{clip.title}”</h3>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Smart reframe moves the crop window to follow the subject instead of always taking the middle.
        Centre crop is the default — nothing changes unless you pick another framing, save it and re-render.
      </p>
      {loading ? (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">Loading framing…</p>
      ) : loadError ? (
        <p role="alert" className="mt-3 text-sm text-red-300">{loadError}</p>
      ) : (
        <>
          {/* Mode picker */}
          <div className="mt-3 flex flex-wrap gap-2" role="group" aria-label="Reframe mode">
            {modeButton('center', 'Centre', false, '')}
            {modeButton('face_track', 'Face tracking', !canTrack, lockHint)}
            {modeButton('manual', 'Manual', false, '')}
            {modeButton('two_person', 'Two-person', !canTrack, lockHint)}
            {modeButton('fit_blur', 'Fit with blurred background', false, '')}
          </div>
          {!canTrack && (
            <p className="mt-2 text-xs text-amber-300">
              Face tracking and two-person framing need the Studio Pro plan — your {plan?.name ?? 'current'} plan does not include them.{' '}
              <Link className="underline" href="/dashboard/upgrade">Upgrade to Studio Pro</Link> to unlock them.
              Centre, manual and fit-with-blurred-background work on every plan.
            </p>
          )}
          {mode === 'face_track' && analysis && analysis.fallback && (
            <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              Face tracking fell back to the centre crop for this clip — {analysis.fallback_reason || 'no face was found in most of the clip.'}
            </p>
          )}

          {/* Analysis summary + fallback, honestly shown */}
          {analysis && (
            <div className="mt-3 rounded-lg border border-[var(--ss-line)] p-3 text-sm text-[var(--ss-muted)]">
              <p>
                Framing analysis: {analysis.frames_checked} frames checked, face in {analysis.frames_with_face}
                {analysis.frames_checked > 0 ? ` (${Math.round((analysis.frames_with_face / analysis.frames_checked) * 100)}%)` : ''}
                {' · '}analysed in {analysis.analysis_seconds}s
                {analysis.truncated ? ' · stopped early at the 2-minute analysis cap' : ''}
                {' · '}content looks like {analysis.content_type}.
              </p>
              {analysis.fallback ? (
                <p className="mt-1 text-amber-200">
                  No face found — using centre crop. {analysis.fallback_reason}
                </p>
              ) : (
                <p className="mt-1 text-green-300">
                  Face tracked — {analysis.keyframes.length} keyframe{analysis.keyframes.length === 1 ? '' : 's'} follow it through the clip.
                  {analysis.two_person_suggested ? ' Two faces were found side by side — two-person layout is suggested below.' : ''}
                </p>
              )}
              {analysis.speaker_note && <p className="mt-1 text-xs text-[var(--ss-faint)]">{analysis.speaker_note}</p>}
            </div>
          )}

          {/* Two-person toggle — shown when suggested, switchable off per clip */}
          {analysis?.two_person_suggested && (
            <label className="mt-3 flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-0.5 h-4 w-4 accent-[var(--ss-accent)]"
                checked={twoPersonOn}
                disabled={!canTrack}
                onChange={(e) => {
                  setTwoPersonOn(e.target.checked);
                  setMode(e.target.checked ? 'two_person' : 'face_track');
                  setDirty(true);
                }}
              />
              <span>
                Two-person layout — stack both faces top and bottom instead of following one.
                {!canTrack && ' (Studio Pro plan needed.)'}
              </span>
            </label>
          )}

          {/* Drag area + live 9:16 preview */}
          <div className="mt-4 flex flex-col gap-4 sm:flex-row">
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium">
                {mode === 'manual'
                  ? panOn
                    ? `Drag the crop window — editing the ${panEdit === 'start' ? 'start' : 'end'} position (slow pan from start to end)`
                    : 'Drag the crop window over the wide frame'
                  : 'Wide frame — the crop window shows where the vertical clip is taken from'}
              </p>
              <div
                ref={frameRef}
                className={`relative mt-2 touch-none overflow-hidden rounded-lg bg-black ${mode === 'manual' ? 'cursor-grab active:cursor-grabbing' : ''}`}
                style={{ aspectRatio: `${sourceWidth ?? 16}/${sourceHeight ?? 9}` }}
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={onPointerUp}
                onPointerLeave={onPointerUp}
                role={mode === 'manual' ? 'application' : undefined}
                aria-label={mode === 'manual' ? 'Drag the crop window to choose the framing' : 'Wide frame with crop window'}
              >
                {frameUrl ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={frameUrl} alt={`Wide frame of ${clip.title} at ${frameT}s`} draggable={false} className="block h-full w-full select-none object-cover" />
                ) : (
                  <div className="flex h-full w-full items-center justify-center text-sm text-[var(--ss-muted)]">Loading frame…</div>
                )}
                {mode === 'two_person' && twoCentres ? (
                  <>
                    <div className="pointer-events-none absolute z-10 rounded border-2 border-[var(--ss-accent)]" style={windowStyle({ x: twoCentres.a, y: 0.5 }, false, halfCropWfrac, halfCropHfrac)} />
                    <div className="pointer-events-none absolute z-10 rounded border-2 border-white/80" style={windowStyle({ x: twoCentres.b, y: 0.5 }, false, halfCropWfrac, halfCropHfrac)} />
                  </>
                ) : mode !== 'fit_blur' && (
                  <>
                    {mode === 'manual' && panOn && (
                      <div className="pointer-events-none absolute z-10 rounded border-2 border-white/70" style={windowStyle(panEdit === 'start' ? endPos : startPos, true)} />
                    )}
                    <div className="pointer-events-none absolute z-10 rounded border-2 border-[var(--ss-accent)]" style={windowStyle(displayCentre)} />
                  </>
                )}
                {mode === 'fit_blur' && (
                  <p className="pointer-events-none absolute inset-x-0 bottom-2 z-10 text-center text-xs font-medium text-white drop-shadow">Whole frame kept — blurred fill behind it</p>
                )}
              </div>
              {mode === 'manual' && panOn && (
                <div className="mt-2 flex gap-2" role="group" aria-label="Pan position to edit">
                  <button type="button" onClick={() => setPanEdit('start')} className={`rounded-lg border px-3 py-1 text-sm ${panEdit === 'start' ? 'border-[var(--ss-accent)] bg-brand-soft text-brand' : 'border-[var(--ss-line)] text-[var(--ss-muted)]'}`}>Edit start position</button>
                  <button type="button" onClick={() => setPanEdit('end')} className={`rounded-lg border px-3 py-1 text-sm ${panEdit === 'end' ? 'border-[var(--ss-accent)] bg-brand-soft text-brand' : 'border-[var(--ss-line)] text-[var(--ss-muted)]'}`}>Edit end position</button>
                </div>
              )}
              {keyframes.length > 0 && (
                <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-[var(--ss-muted)]">
                  <span>Frame at:</span>
                  {[0, ...keyframes.map((k) => k.t)].filter((v, i, a) => a.indexOf(v) === i).slice(0, 4).map((t) => (
                    <button key={t} type="button" onClick={() => { setFrameT(t); loadFrame(t); }} className={`rounded-lg border px-2 py-1 ${frameT === t ? 'border-[var(--ss-accent)] bg-brand-soft text-brand' : 'border-[var(--ss-line)]'}`}>{t}s</button>
                  ))}
                </div>
              )}
            </div>
            <div className="shrink-0">
              <p className="text-sm font-medium">Live 9:16 preview</p>
              <div className="relative mt-2 h-80 w-44 overflow-hidden rounded-lg bg-black">
                {frameUrl ? (
                  mode === 'two_person' && twoCentres ? (
                    <>
                      <div className="absolute inset-x-0 top-0 h-1/2 overflow-hidden">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={frameUrl} alt="" draggable={false} style={previewImgStyle({ x: twoCentres.a, y: 0.5 }, halfCropWfrac, halfCropHfrac)} />
                      </div>
                      <div className="absolute inset-x-0 bottom-0 h-1/2 overflow-hidden">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={frameUrl} alt="" draggable={false} style={previewImgStyle({ x: twoCentres.b, y: 0.5 }, halfCropWfrac, halfCropHfrac)} />
                      </div>
                      <div className="absolute inset-x-0 top-1/2 h-px bg-white/60" />
                    </>
                  ) : mode === 'fit_blur' ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={frameUrl} alt="" draggable={false} className="h-full w-full object-cover" />
                  ) : (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={frameUrl} alt="" draggable={false} style={previewImgStyle(displayCentre)} />
                  )
                ) : (
                  <div className="flex h-full w-full items-center justify-center text-sm text-[var(--ss-muted)]">Loading…</div>
                )}
              </div>
              <p className="mt-1 w-44 text-xs text-[var(--ss-faint)]">
                {mode === 'two_person' ? 'Two-person layout: one face per half.' : mode === 'fit_blur' ? 'Whole frame with a blurred fill.' : 'What the vertical clip shows at this framing.'}
              </p>
            </div>
          </div>

          {/* Manual controls: centre numbers + slow pan */}
          {mode === 'manual' && (
            <div className="mt-4 space-y-3 rounded-lg border border-[var(--ss-line)] p-3">
              <div className="flex flex-wrap gap-3">
                <div>
                  <label className="field-label" htmlFor="reframe-cx">Centre X (%)</label>
                  <input id="reframe-cx" type="number" min={0} max={100} step={1} className="field w-24" value={Math.round(editCentre.x * 100)} onChange={(e) => {
                    const v = clampCentre(Number(e.target.value) / 100 || 0, editCentre.y);
                    if (panOn) { if (panEdit === 'start') setStartPos(v); else setEndPos(v); } else setManual(v);
                    setDirty(true);
                  }} />
                </div>
                <div>
                  <label className="field-label" htmlFor="reframe-cy">Centre Y (%)</label>
                  <input id="reframe-cy" type="number" min={0} max={100} step={1} className="field w-24" value={Math.round(editCentre.y * 100)} onChange={(e) => {
                    const v = clampCentre(editCentre.x, Number(e.target.value) / 100 || 0);
                    if (panOn) { if (panEdit === 'start') setStartPos(v); else setEndPos(v); } else setManual(v);
                    setDirty(true);
                  }} />
                </div>
              </div>
              <label className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-0.5 h-4 w-4 accent-[var(--ss-accent)]"
                  checked={panOn}
                  disabled={!canTrack}
                  onChange={(e) => { setPanOn(e.target.checked); setDirty(true); }}
                />
                <span>
                  Slow pan — start at one position and drift to another over the clip (saved as crop keyframes).
                  {!canTrack && ' Needs the Studio Pro plan — a moving crop is face tracking.'}
                </span>
              </label>
              {panOn && <p className="text-xs text-[var(--ss-muted)]">Start: {Math.round(startPos.x * 100)}%, {Math.round(startPos.y * 100)}% · End: {Math.round(endPos.x * 100)}%, {Math.round(endPos.y * 100)}% · over {duration}s.</p>}
            </div>
          )}

          {/* Actions */}
          <div className="mt-4 flex flex-wrap gap-2">
            <button className="btn-outline justify-center" onClick={startAnalyze} disabled={busy || (analyzeJob != null && !['done', 'failed', 'cancelled'].includes(analyzeJob.status))}>
              {analyzeJob && !['done', 'failed', 'cancelled'].includes(analyzeJob.status) ? 'Analysing framing…' : 'Analyze framing'}
            </button>
            <button className="btn-brand justify-center" onClick={saveFraming} disabled={saving || busy}>Save framing</button>
            <button className="btn-outline justify-center" onClick={backToCentre} disabled={saving || busy}>Back to centre crop</button>
            <button className="btn-outline justify-center" onClick={startPreview} disabled={previewBusy || dirty} title={dirty ? 'Save the framing first — the preview uses the saved framing.' : undefined}>
              {previewBusy ? 'Rendering preview…' : 'Preview tracked clip'}
            </button>
            <button className="btn-brand justify-center" onClick={startReframeRender} disabled={busy || dirty || (renderJob != null && !['done', 'failed', 'cancelled'].includes(renderJob.status))} title={dirty ? 'Save the framing first — the re-render uses the saved framing.' : undefined}>
              Re-render with this framing
            </button>
          </div>
          {dirty && <p className="mt-2 text-xs text-amber-300">Unsaved changes — save the framing before previewing or re-rendering.</p>}
          {analyzeJob && !['done', 'failed', 'cancelled'].includes(analyzeJob.status) && (
            <div className="mt-4"><LiveProgress jobId={analyzeJob.id} /></div>
          )}
          {renderJob && !['done', 'failed', 'cancelled'].includes(renderJob.status) && (
            <div className="mt-4"><LiveProgress jobId={renderJob.id} /></div>
          )}
          {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
          {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
          {previewUrl && (
            <div className="mt-4">
              <h4 className="text-sm font-medium">Tracked preview{previewMeta ? ` — ${previewMeta.width}×${previewMeta.height}, ${previewMeta.duration_sec}s` : ''}</h4>
              <p className="mt-1 text-xs text-[var(--ss-muted)]">Low-res preview of the first few seconds with the saved framing — check it before the full re-render.</p>
              <video key={previewUrl} src={previewUrl} controls playsInline preload="metadata" className="mt-2 h-80 w-44 rounded-lg bg-black object-cover" />
            </div>
          )}
          <p className="mt-3 text-xs text-[var(--ss-faint)]">
            Re-rendering crops only this clip with the saved framing — the transcript and captions are reused, nothing is re-transcribed.
            The server checks your plan on every save and re-render; the lock above is only a shortcut.
          </p>
        </>
      )}
    </div>
  );
}

'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { Upload } from 'lucide-react';
import LiveProgress from '@/components/LiveProgress';
import { fetchPlans, fetchUsage, uploadVideo, type Plan, type UploadResult, type UsageSummary } from '@/lib/api';
import { formatResetTime, formatResetsIn, parseLimitDetail, type LimitDetail } from '@/lib/limits';
import LimitErrorNotice from '@/components/LimitErrorNotice';

/** Real upload form (Phase 2). The file goes to POST /api/upload;
 *  the progress bar shows real bytes sent (XHR upload progress),
 *  and once the API answers 202 the LiveProgress below watches the
 *  real validation job — its percent only moves when the worker
 *  actually checks the video. Nothing here is a fake timer. */
export default function UploadForm() {
  const [plans, setPlans] = useState<Plan[]>([]);
  const [planSlug, setPlanSlug] = useState('starter');
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState('');
  const [uploading, setUploading] = useState(false);
  const [sent, setSent] = useState(0);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState('');
  const [limitError, setLimitError] = useState<LimitDetail | null>(null);
  const [result, setResult] = useState<UploadResult | null>(null);
  // Weekly usage from GET /api/usage — never hardcoded.
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  // Video length in seconds, read from the picked file itself.
  const [durationSec, setDurationSec] = useState<number | null>(null);

  useEffect(() => {
    fetchPlans().then(setPlans).catch(() => setPlans([]));
    // Best-effort: if usage cannot be loaded, the upload still
    // works — the server enforces the limits and answers honestly.
    fetchUsage().then(setUsage).catch(() => setUsage(null));
  }, []);

  const plan = plans.find((p) => p.slug === planSlug) ?? null;

  // Whole processing minutes this video will use (one minute of
  // video = one processing minute, rounded up).
  const videoMinutes = durationSec == null ? null : Math.max(1, Math.ceil(durationSec / 60));
  const weeklyLeft = usage ? Math.max(0, usage.weekly.limit - usage.weekly.used) : null;
  // Extra minutes cover the shortfall after plan minutes — the
  // server spends them before it blocks a job, so they count here.
  const extraLeft = usage ? Math.max(0, Math.floor(usage.extra_minutes ?? usage.topup_minutes ?? 0)) : null;
  // Which limit blocks this video, if any — weekly only. Plan
  // minutes + Extra minutes together must cover the video.
  const totalLeft = weeklyLeft != null && extraLeft != null
    ? weeklyLeft + extraLeft
    : null;
  const blockingLimit = videoMinutes != null && weeklyLeft != null && totalLeft != null
    ? videoMinutes > totalLeft
      ? 'weekly' as const
      : null
    : null;
  const blockingResetsAt = blockingLimit === 'weekly' ? usage?.weekly.resets_at ?? null : null;
  // The blocked-job sheet: exact shortage + reset time + the right
  // action (Buy minutes on a paid plan, Upgrade on the Free plan).
  const blockingDetail: LimitDetail | null = blockingLimit && videoMinutes != null && totalLeft != null
    ? {
        code: 'WEEKLY_LIMIT',
        message: `This video needs ${videoMinutes} processing minutes, but your weekly limit does not cover it.`,
        resets_at: blockingResetsAt,
        action: planSlug === 'starter' ? 'upgrade' : 'topup',
        needed: videoMinutes,
        available: totalLeft,
      }
    : null;

  function pickFile(f: File | null) {
    setFile(f);
    setError('');
    setLimitError(null);
    setResult(null);
    setDurationSec(null);
    if (f && !name) setName(f.name.replace(/\.[^.]+$/, ''));
    if (f) {
      // Read the video length from the file itself (no upload).
      const url = URL.createObjectURL(f);
      const v = document.createElement('video');
      v.preload = 'metadata';
      v.onloadedmetadata = () => { setDurationSec(v.duration); URL.revokeObjectURL(url); };
      v.onerror = () => URL.revokeObjectURL(url);
      v.src = url;
    }
  }

  async function submit() {
    if (!file) { setError('Choose a video file first.'); return; }
    if (blockingLimit && blockingDetail) {
      setLimitError(blockingDetail);
      setError('');
      return;
    }
    if (plan && file.size > plan.max_upload_mb * 1024 * 1024) {
      setError(`This file is ${(file.size / (1024 * 1024)).toFixed(1)} MB — the ${plan.name} plan allows max ${plan.max_upload_mb} MB per video.`);
      return;
    }
    setUploading(true); setError(''); setLimitError(null); setResult(null); setSent(0); setTotal(file.size);
    try {
      const res = await uploadVideo(file, { name: name.trim() || undefined, planSlug }, (loaded, t) => {
        setSent(loaded); setTotal(t);
      });
      setResult(res);
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setLimitError(limit); setError(''); }
      else setError(e instanceof Error ? e.message : 'Upload failed.');
    }
    setUploading(false);
  }

  const pct = total > 0 ? Math.round((sent / total) * 100) : 0;

  return (
    <div>
      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <label className="field-label" htmlFor="upload-file">Video file (mp4, mov or webm)</label>
          <input
            id="upload-file"
            type="file"
            accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm"
            className="field mt-1"
            onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
            disabled={uploading}
          />
          {file && <p className="mt-1 text-xs text-[var(--ss-faint)]">{file.name} — {(file.size / (1024 * 1024)).toFixed(1)} MB</p>}
        </div>
        <div>
          <label className="field-label" htmlFor="upload-name">Project name</label>
          <input
            id="upload-name"
            type="text"
            value={name}
            maxLength={200}
            placeholder="My long video"
            className="field mt-1"
            onChange={(e) => setName(e.target.value)}
            disabled={uploading}
          />
        </div>
      </div>
      <div className="mt-3">
        <label className="field-label" htmlFor="upload-plan">Plan (limits come from the plan)</label>
        <select
          id="upload-plan"
          value={planSlug}
          className="field mt-1"
          onChange={(e) => setPlanSlug(e.target.value)}
          disabled={uploading}
        >
          {plans.map((p) => (
            <option key={p.slug} value={p.slug}>
              {p.name} — max {p.max_video_minutes} min, {p.max_upload_mb} MB per video
            </option>
          ))}
        </select>
      </div>
      {file && videoMinutes != null && usage && (
        <p className="mt-3 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] p-3 text-sm text-[var(--ss-muted)]">
          This video will use <strong className="text-[var(--ss-text)]">{videoMinutes} processing minutes</strong>. You have{' '}
          <strong className="text-[var(--ss-text)]">{weeklyLeft} minutes left this week</strong>
          {extraLeft != null && extraLeft > 0 && (
            <>, plus <strong className="text-[var(--ss-text)]">{extraLeft} Extra minutes</strong></>
          )}.
          {blockingLimit && (
            <>
              {' '}Your weekly limit does not cover this video
              {blockingResetsAt ? ` — it resets ${formatResetsIn(blockingResetsAt)} (${formatResetTime(blockingResetsAt)})` : ''}.
              {' '}Upload a shorter video, or <Link href="/dashboard/upgrade" className="font-semibold text-brand">upgrade your plan</Link>.
            </>
          )}
        </p>
      )}
      {uploading && (
        <div className="mt-4">
          <div className="h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]">
            <div className="h-full rounded-lg bg-[var(--ss-ember)] transition-all" style={{ width: `${pct}%` }} />
          </div>
          <p className="mt-1 text-xs text-[var(--ss-muted)]">Uploading… {pct}% ({(sent / (1024 * 1024)).toFixed(1)} / {(total / (1024 * 1024)).toFixed(1)} MB)</p>
        </div>
      )}
      {error && <p className="mt-3 rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}
      {/* Server-side block (limitError) or the client-side pre-check
          (blockingDetail, shown as soon as the picked video is too
          long for the minutes left) — either opens the bottom sheet. */}
      <LimitErrorNotice detail={limitError ?? blockingDetail} />
      <button
        type="button"
        onClick={submit}
        disabled={uploading || !file || blockingLimit !== null}
        title={blockingLimit ? `Your weekly limit does not cover this video — it resets ${blockingResetsAt ? formatResetTime(blockingResetsAt) : 'soon'}.` : undefined}
        className="btn-brand mt-4 disabled:opacity-50"
      >
        <Upload size={18} /> {uploading ? 'Uploading…' : blockingLimit ? 'Over your weekly limit' : 'Upload video'}
      </button>
      <p className="mt-2 text-xs text-[var(--ss-faint)]">Uploads are limited to 5 per hour. The video is checked with ffprobe after upload — a file that is not a real video, or longer than your plan allows, fails honestly and is deleted.</p>
      {result && (
        <div className="mt-4">
          <p className="text-sm text-green-300">Stored on {result.storage_backend} — validation job queued (position {result.queue_position}).</p>
          <div className="mt-3">
            <LiveProgress jobId={result.job.id} downloadHref={`/dashboard/projects/${result.project.id}`} />
          </div>
          <Link href={`/dashboard/projects/${result.project.id}`} className="btn-outline mt-3">Open project →</Link>
        </div>
      )}
    </div>
  );
}

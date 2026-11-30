'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { Upload } from 'lucide-react';
import LiveProgress from '@/components/LiveProgress';
import { fetchImportStatus, fetchPlans, fetchUsage, fetchUsageForWorkspace, fetchWorkspaces, getActiveWorkspaceId, importVideoLink, setActiveWorkspaceId, uploadVideo, uploadVideoChunked, type ChunkedUploadError, type LinkImportStatus, type Plan, type UploadResult, type UsageSummary, type WorkspaceSummary, type WorkspaceUsage } from '@/lib/api';
import { formatResetTime, formatResetsIn, parseLimitDetail, type LimitDetail } from '@/lib/limits';
import { estimateVideoMinutes } from '@/lib/videoMinutes';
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
  // Chunked upload resume: when a connection drop interrupts the
  // upload, the server keeps the confirmed chunks and the session id
  // — Resume continues from the last confirmed chunk, never from zero.
  const [resumeUploadId, setResumeUploadId] = useState<string | null>(null);
  const [resumeChunks, setResumeChunks] = useState(0);
  const [resumeTotalChunks, setResumeTotalChunks] = useState(0);
  // Paste-a-link mode: the same form, but the video comes from a
  // link to your own video (YouTube, Google Drive, or a direct
  // video link) instead of a file. The server fetches it and the
  // video then flows through the exact same pipeline as an upload.
  const [mode, setMode] = useState<'file' | 'link'>('file');
  const [linkUrl, setLinkUrl] = useState('');
  const [importing, setImporting] = useState(false);
  const [importStatus, setImportStatus] = useState<LinkImportStatus | null>(null);
  // Weekly usage from GET /api/usage — never hardcoded. When the
  // upload targets a team workspace this is the workspace pool
  // (GET /api/usage?workspace_id=), resolved from the OWNER's plan.
  const [usage, setUsage] = useState<UsageSummary | WorkspaceUsage | null>(null);
  // The workspace this upload will land in: undefined while the
  // stored choice is still resolving, null for the personal
  // workspace, a team row when a team workspace is active. The
  // choice comes from the switcher (DashboardNav) or the workspace
  // page's upload entry, both of which write it to localStorage.
  const [targetWs, setTargetWs] = useState<WorkspaceSummary | null | undefined>(undefined);
  // Video length in seconds, read from the picked file itself.
  const [durationSec, setDurationSec] = useState<number | null>(null);

  useEffect(() => {
    fetchPlans().then(setPlans).catch(() => setPlans([]));
    // Best-effort: if usage cannot be loaded, the upload still
    // works — the server enforces the limits and answers honestly.
    fetchWorkspaces().then((list) => {
      const stored = getActiveWorkspaceId();
      const row = stored ? list.find((w) => w.id === stored) ?? null : null;
      if (stored && !row) {
        // A stored workspace the user no longer belongs to: drop
        // back to personal, so the form never names a dead room.
        setActiveWorkspaceId(null);
        setTargetWs(null);
        fetchUsage().then(setUsage).catch(() => setUsage(null));
        return;
      }
      setTargetWs(row && row.kind === 'team' ? row : null);
      if (row && row.kind === 'team') {
        // The pool numbers are Owner/Admin only — an Editor gets a
        // 403 here, so usage stays unknown and the server enforces
        // the limits when the upload lands (no client-side block).
        if (row.my_role === 'viewer') { setUsage(null); return; }
        fetchUsageForWorkspace(row.id).then(setUsage).catch(() => setUsage(null));
      } else {
        fetchUsage().then(setUsage).catch(() => setUsage(null));
      }
    }).catch(() => { setTargetWs(null); fetchUsage().then(setUsage).catch(() => setUsage(null)); });
  }, []);

  const plan = plans.find((p) => p.slug === planSlug) ?? null;

  // While a link import runs, poll its real progress every 2 s —
  // downloaded bytes straight from the server, never a timer.
  useEffect(() => {
    if (!importing || !importStatus) return;
    if (importStatus.status === 'done' || importStatus.status === 'failed') {
      setImporting(false);
      if (importStatus.status === 'failed') setError(importStatus.error ?? 'The import failed.');
      return;
    }
    const timer = setInterval(async () => {
      try {
        const next = await fetchImportStatus(importStatus.import_id);
        setImportStatus(next);
        if (next.status === 'done' || next.status === 'failed') {
          setImporting(false);
          if (next.status === 'failed') setError(next.error ?? 'The import failed.');
        }
      } catch {
        // One failed poll never kills the import — the next tick retries.
      }
    }, 2000);
    return () => clearInterval(timer);
  }, [importing, importStatus?.import_id, importStatus?.status]);

  // Whole processing minutes this video will use (one minute of
  // video = one processing minute, rounded up). estimateVideoMinutes
  // rounds the float duration to the nearest second first — a "1:00"
  // file is really 60.04s, and ceil-ing the raw float would wrongly
  // call that 2 minutes while the server charges 1.0.
  const videoMinutes = estimateVideoMinutes(durationSec);
  // A null weekly limit means unlimited (Business) — no client-side
  // block, the server enforces whatever the plan actually allows.
  const weeklyLeft = usage && usage.weekly.limit != null
    ? Math.max(0, usage.weekly.limit - usage.weekly.used)
    : null;
  // Extra minutes cover the shortfall after plan minutes — the
  // server spends them before it blocks a job, so they count here.
  const extraLeft = usage ? Math.max(0, Math.floor(usage.extra_minutes ?? usage.topup_minutes ?? 0)) : null;
  // Which limit blocks this video, if any — weekly only. Plan
  // minutes + Extra minutes together must cover the video. This is
  // a PERSONAL-workspace check only: when the upload targets a team
  // workspace the owner's pool governs and the client cannot know
  // it (Editors cannot even read the pool), so no client-side block
  // — the server answers honestly with a 422 when it does not fit.
  const totalLeft = weeklyLeft != null && extraLeft != null
    ? weeklyLeft + extraLeft
    : null;
  const isWorkspaceTarget = targetWs != null;
  const viewerBlocked = isWorkspaceTarget && targetWs.my_role === 'viewer';
  const blockingLimit = !isWorkspaceTarget && videoMinutes != null && weeklyLeft != null && totalLeft != null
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
    if (viewerBlocked) {
      setError(`You can view the ${targetWs?.name ?? 'workspace'} workspace, but only Editors and above can upload videos to it.`);
      return;
    }
    if (blockingLimit && blockingDetail) {
      setLimitError(blockingDetail);
      setError('');
      return;
    }
    // The per-file size check is personal-plan based too: for a
    // workspace upload the OWNER's plan governs, so the server
    // enforces it and answers honestly when the file is too big.
    if (!isWorkspaceTarget && plan && file.size > plan.max_upload_mb * 1024 * 1024) {
      setError(`This file is ${(file.size / (1024 * 1024)).toFixed(1)} MB — the ${plan.name} plan allows max ${plan.max_upload_mb} MB per video.`);
      return;
    }
    setUploading(true); setError(''); setLimitError(null); setResult(null); setSent(0); setTotal(file.size);
    try {
      // Chunked upload (~5 MB chunks, per-chunk retry): a dropped
      // connection only loses the chunk in flight. On failure the
      // error carries the session id, so the button becomes Resume
      // and the upload continues from the last confirmed chunk.
      const res = await uploadVideoChunked(
        file,
        { name: name.trim() || undefined, planSlug, workspaceId: targetWs?.id, resumeUploadId: resumeUploadId ?? undefined },
        (loaded, t) => { setSent(loaded); setTotal(t); },
      );
      setResult(res);
      setResumeUploadId(null); setResumeChunks(0); setResumeTotalChunks(0);
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setLimitError(limit); setError(''); }
      else {
        const chunked = e as ChunkedUploadError;
        if (chunked.uploadId) {
          setResumeUploadId(chunked.uploadId);
          setResumeChunks(chunked.received?.length ?? 0);
          setResumeTotalChunks(Math.ceil(file.size / (5 * 1024 * 1024)));
          if (chunked.status) {
            // The SERVER answered with a real reason (4xx/5xx) — show
            // it as itself, not "Connection dropped". A server error
            // is not a connection drop. The chunks are saved, so
            // Resume still works once the cause is fixed.
            setError(`${chunked.message} Your upload is saved — tap Resume to try again.`);
          } else {
            setError('Connection dropped — your upload is saved. Tap Resume to continue from where it stopped.');
          }
        } else setError(e instanceof Error ? e.message : 'Upload failed.');
      }
    }
    setUploading(false);
  }

  // Back to the personal workspace (used by the viewer notice).
  function switchToPersonal() {
    setActiveWorkspaceId(null);
    setTargetWs(null);
    setError('');
    fetchUsage().then(setUsage).catch(() => setUsage(null));
  }

  async function submitLink() {
    const url = linkUrl.trim();
    if (!url) { setError('Paste a video link first.'); return; }
    if (viewerBlocked) {
      setError(`You can view the ${targetWs?.name ?? 'workspace'} workspace, but only Editors and above can upload videos to it.`);
      return;
    }
    setImporting(true); setError(''); setLimitError(null); setImportStatus(null); setResult(null);
    try {
      const res = await importVideoLink(url, { name: name.trim() || undefined, planSlug, workspaceId: targetWs?.id });
      setImportStatus({
        import_id: res.import_id, status: 'downloading', source: res.source, title: res.title,
        bytes_downloaded: 0, total_bytes: null, error: null, project_id: null, job_id: null,
      });
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setLimitError(limit); setError(''); }
      else setError(e instanceof Error ? e.message : 'Import failed.');
      setImporting(false);
    }
  }

  const pct = total > 0 ? Math.round((sent / total) * 100) : 0;
  const importTotal = importStatus?.total_bytes ?? null;
  const importPct = importTotal && importTotal > 0
    ? Math.round(((importStatus?.bytes_downloaded ?? 0) / importTotal) * 100)
    : null;

  return (
    <div>
      {/* Upload a file, or paste a link to your own video — the
          video ends up in the same place either way. */}
      <div className="mb-4 flex gap-2" role="tablist" aria-label="Add a video">
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'file'}
          onClick={() => { if (!uploading && !importing) { setMode('file'); setError(''); setImportStatus(null); } }}
          disabled={uploading || importing}
          className={`rounded-lg px-3 py-1.5 text-sm font-medium ${mode === 'file' ? 'bg-[var(--ss-accent)] text-black' : 'bg-[var(--ss-raised)] text-[var(--ss-muted)] hover:text-[var(--ss-text)]'}`}
        >
          Upload a file
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'link'}
          onClick={() => { if (!uploading && !importing) { setMode('link'); setError(''); setResult(null); } }}
          disabled={uploading || importing}
          className={`rounded-lg px-3 py-1.5 text-sm font-medium ${mode === 'link' ? 'bg-[var(--ss-accent)] text-black' : 'bg-[var(--ss-raised)] text-[var(--ss-muted)] hover:text-[var(--ss-text)]'}`}
        >
          Paste a link
        </button>
      </div>
      {mode === 'file' && (
      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <label className="field-label" htmlFor="upload-file">Video file (mp4, mov or webm)</label>
          <div className="relative mt-1 flex items-center rounded-xl border border-[var(--ss-line-strong)] bg-[var(--ss-canvas)] p-1.5 focus-within:border-[var(--ss-accent)] focus-within:ring-1 focus-within:ring-[var(--ss-accent)]">
            <label htmlFor="upload-file" className={`cursor-pointer rounded-lg bg-[var(--ss-raised)] px-3 py-1.5 text-xs font-medium text-[var(--ss-text)] transition-colors hover:bg-[var(--ss-line)] ${uploading ? 'pointer-events-none opacity-50' : ''}`}>
              Choose File
            </label>
            <input
              id="upload-file"
              type="file"
              accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm"
              className="hidden"
              onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
              disabled={uploading}
            />
            <span className="ml-3 truncate text-xs text-[var(--ss-muted)]">{file ? `${file.name} — ${(file.size / (1024 * 1024)).toFixed(1)} MB` : 'No file chosen'}</span>
          </div>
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
      )}
      {mode === 'link' && (
      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <label className="field-label" htmlFor="upload-link">Link to your own video</label>
          <input
            id="upload-link"
            type="url"
            value={linkUrl}
            maxLength={2048}
            placeholder="https://www.youtube.com/watch?v=…"
            className="field mt-1"
            onChange={(e) => { setLinkUrl(e.target.value); setError(''); setImportStatus(null); }}
            disabled={importing}
          />
          <p className="mt-1 text-xs text-[var(--ss-muted)]">YouTube, Google Drive, or a direct video link (mp4, mov or webm). The Drive file must be shared as &lsquo;Anyone with the link&rsquo;.</p>
        </div>
        <div>
          <label className="field-label" htmlFor="upload-name-link">Project name</label>
          <input
            id="upload-name-link"
            type="text"
            value={name}
            maxLength={200}
            placeholder="My long video"
            className="field mt-1"
            onChange={(e) => setName(e.target.value)}
            disabled={importing}
          />
        </div>
      </div>
      )}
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
      {/* Where this video will land — said plainly, never assumed.
          Personal by default; the team workspace the switcher (or
          the workspace page's upload entry) selected. A Viewer can
          never upload into a workspace: the button stays disabled
          and the server would refuse anyway (Editor+). */}
      {targetWs === undefined ? null : targetWs === null ? (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">This video will go to your personal workspace.</p>
      ) : viewerBlocked ? (
        <div className="mt-3 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] p-3">
          <p className="text-sm text-[var(--ss-muted)]">
            You can view the <strong className="text-[var(--ss-text)]">{targetWs.name}</strong> workspace, but only Editors and above can upload videos to it.
          </p>
          <button type="button" className="btn-outline mt-2" onClick={switchToPersonal} disabled={uploading}>
            Switch to your personal workspace
          </button>
        </div>
      ) : (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">
          This video will go to the <strong className="text-[var(--ss-text)]">{targetWs.name}</strong> workspace. It uses the workspace owner&apos;s plan and the workspace storage.
        </p>
      )}
      {mode === 'file' && file && videoMinutes != null && usage && (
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
      {mode === 'file' && uploading && (
        <div className="mt-4">
          <div className="h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]">
            <div className="h-full rounded-lg bg-[var(--ss-accent)] transition-all" style={{ width: `${pct}%` }} />
          </div>
          <p className="mt-1 text-xs text-[var(--ss-muted)]">Uploading… {pct}% ({(sent / (1024 * 1024)).toFixed(1)} / {(total / (1024 * 1024)).toFixed(1)} MB)</p>
        </div>
      )}
      {mode === 'link' && importing && importStatus && (
        <div className="mt-4">
          <div className="h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]">
            <div className="h-full rounded-lg bg-[var(--ss-accent)] transition-all" style={{ width: `${importPct ?? 0}%` }} />
          </div>
          <p className="mt-1 text-xs text-[var(--ss-muted)]">
            {importStatus.status === 'processing'
              ? 'Video fetched — checking it now…'
              : importPct != null
                ? `Downloading… ${importPct}% (${((importStatus.bytes_downloaded ?? 0) / (1024 * 1024)).toFixed(1)} / ${((importStatus.total_bytes ?? 0) / (1024 * 1024)).toFixed(1)} MB)`
                : `Downloading… ${((importStatus.bytes_downloaded ?? 0) / (1024 * 1024)).toFixed(1)} MB so far`}
            {importStatus.title ? ` — ${importStatus.title}` : ''}
          </p>
        </div>
      )}
      {error && <p className="mt-3 rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}
      {resumeUploadId && !uploading && (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">Upload paused — {resumeChunks} of {resumeTotalChunks} chunks already saved on the server. Nothing is lost.</p>
      )}
      {/* Server-side block (limitError) or the client-side pre-check
          (blockingDetail, shown as soon as the picked video is too
          long for the minutes left) — either opens the bottom sheet. */}
      <LimitErrorNotice detail={limitError ?? blockingDetail} />
      {mode === 'file' ? (
      <button
        type="button"
        onClick={submit}
        disabled={uploading || !file || blockingLimit !== null || viewerBlocked}
        title={viewerBlocked ? 'Only Editors and above can upload videos to this workspace.' : blockingLimit ? `Your weekly limit does not cover this video — it resets ${blockingResetsAt ? formatResetTime(blockingResetsAt) : 'soon'}.` : undefined}
        className="btn-brand mt-4 disabled:opacity-50"
      >
        <Upload size={18} /> {uploading ? 'Uploading…' : viewerBlocked ? 'Viewers cannot upload here' : blockingLimit ? 'Over your weekly limit' : resumeUploadId ? 'Resume upload' : 'Upload video'}
      </button>
      ) : (
      <button
        type="button"
        onClick={submitLink}
        disabled={importing || !linkUrl.trim() || viewerBlocked}
        title={viewerBlocked ? 'Only Editors and above can upload videos to this workspace.' : undefined}
        className="btn-brand mt-4 disabled:opacity-50"
      >
        <Upload size={18} /> {importing ? 'Importing…' : viewerBlocked ? 'Viewers cannot upload here' : 'Import video from link'}
      </button>
      )}
      <p className="mt-2 text-xs text-[var(--ss-faint)]">Uploads are limited to 5 per hour — a link import counts as one upload. The video is checked with ffprobe after it lands — a file that is not a real video, or longer than your plan allows, fails honestly and is deleted.</p>
      {result && (
        <div className="mt-4">
          <p className="text-sm text-green-300">Stored on {result.storage_backend} — validation job queued (position {result.queue_position}).</p>
          <div className="mt-3">
            <LiveProgress jobId={result.job.id} downloadHref={`/dashboard/projects/${result.project.id}`} />
          </div>
          <Link href={`/dashboard/projects/${result.project.id}`} className="btn-outline mt-3">Open project →</Link>
        </div>
      )}
      {mode === 'link' && importStatus && importStatus.status === 'done' && importStatus.project_id && importStatus.job_id && (
        <div className="mt-4">
          <p className="text-sm text-green-300">Video fetched — validation job queued.</p>
          <div className="mt-3">
            <LiveProgress jobId={importStatus.job_id} downloadHref={`/dashboard/projects/${importStatus.project_id}`} />
          </div>
          <Link href={`/dashboard/projects/${importStatus.project_id}`} className="btn-outline mt-3">Open project →</Link>
        </div>
      )}
    </div>
  );
}

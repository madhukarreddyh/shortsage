'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { Upload } from 'lucide-react';
import LiveProgress from '@/components/LiveProgress';
import { fetchPlans, uploadVideo, type Plan, type UploadResult } from '@/lib/api';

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
  const [result, setResult] = useState<UploadResult | null>(null);

  useEffect(() => {
    fetchPlans().then(setPlans).catch(() => setPlans([]));
  }, []);

  const plan = plans.find((p) => p.slug === planSlug) ?? null;

  function pickFile(f: File | null) {
    setFile(f);
    setError('');
    setResult(null);
    if (f && !name) setName(f.name.replace(/\.[^.]+$/, ''));
  }

  async function submit() {
    if (!file) { setError('Choose a video file first.'); return; }
    if (plan && file.size > plan.max_file_mb * 1024 * 1024) {
      setError(`This file is ${(file.size / (1024 * 1024)).toFixed(1)} MB — the ${plan.name} plan allows max ${plan.max_file_mb} MB per video.`);
      return;
    }
    setUploading(true); setError(''); setResult(null); setSent(0); setTotal(file.size);
    try {
      const res = await uploadVideo(file, { name: name.trim() || undefined, planSlug }, (loaded, t) => {
        setSent(loaded); setTotal(t);
      });
      setResult(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Upload failed.');
    }
    setUploading(false);
  }

  const pct = total > 0 ? Math.round((sent / total) * 100) : 0;

  return (
    <div>
      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <label className="text-sm text-gray-400" htmlFor="upload-file">Video file (mp4, mov or webm)</label>
          <input
            id="upload-file"
            type="file"
            accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm"
            className="mt-1 w-full rounded-lg border border-[#2c2c44] bg-[#171724] px-3 py-2 text-sm"
            onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
            disabled={uploading}
          />
          {file && <p className="mt-1 text-xs text-gray-500">{file.name} — {(file.size / (1024 * 1024)).toFixed(1)} MB</p>}
        </div>
        <div>
          <label className="text-sm text-gray-400" htmlFor="upload-name">Project name</label>
          <input
            id="upload-name"
            type="text"
            value={name}
            maxLength={200}
            placeholder="My long video"
            className="mt-1 w-full rounded-lg border border-[#2c2c44] bg-[#171724] px-3 py-2 text-sm"
            onChange={(e) => setName(e.target.value)}
            disabled={uploading}
          />
        </div>
      </div>
      <div className="mt-3">
        <label className="text-sm text-gray-400" htmlFor="upload-plan">Plan (limits come from the plan)</label>
        <select
          id="upload-plan"
          value={planSlug}
          className="mt-1 w-full rounded-lg border border-[#2c2c44] bg-[#171724] px-3 py-2 text-sm"
          onChange={(e) => setPlanSlug(e.target.value)}
          disabled={uploading}
        >
          {plans.map((p) => (
            <option key={p.slug} value={p.slug}>
              {p.name} — max {p.max_duration_min} min, {p.max_file_mb} MB per video
            </option>
          ))}
        </select>
      </div>
      {uploading && (
        <div className="mt-4">
          <div className="h-2 w-full overflow-hidden rounded-full bg-[#2c2c44]">
            <div className="h-full rounded-full bg-violet-500 transition-all" style={{ width: `${pct}%` }} />
          </div>
          <p className="mt-1 text-xs text-gray-400">Uploading… {pct}% ({(sent / (1024 * 1024)).toFixed(1)} / {(total / (1024 * 1024)).toFixed(1)} MB)</p>
        </div>
      )}
      {error && <p className="mt-3 rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}
      <button type="button" onClick={submit} disabled={uploading || !file} className="btn-primary mt-4 disabled:opacity-50">
        <Upload size={18} /> {uploading ? 'Uploading…' : 'Upload video'}
      </button>
      <p className="mt-2 text-xs text-gray-500">Uploads are limited to 5 per hour. The video is checked with ffprobe after upload — a file that is not a real video, or longer than your plan allows, fails honestly and is deleted.</p>
      {result && (
        <div className="mt-4">
          <p className="text-sm text-green-300">Stored on {result.storage_backend} — validation job queued (position {result.queue_position}).</p>
          <div className="mt-3">
            <LiveProgress jobId={result.job.id} downloadHref={`/dashboard/projects/${result.project.id}`} />
          </div>
          <Link href={`/dashboard/projects/${result.project.id}`} className="btn-ghost mt-3">Open project →</Link>
        </div>
      )}
    </div>
  );
}

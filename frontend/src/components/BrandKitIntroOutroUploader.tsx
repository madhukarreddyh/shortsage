'use client';
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import {
  BrandKitError, brandFileObjectUrl, deleteIntro, deleteOutro, uploadIntro, uploadOutro,
  type BrandClip,
} from '@/lib/brandkit';

const MAX_SECONDS = 5;

/** Read a video file's length without uploading it. */
function probeDuration(file: File): Promise<number> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const video = document.createElement('video');
    video.preload = 'metadata';
    video.onloadedmetadata = () => {
      const d = video.duration;
      URL.revokeObjectURL(url);
      resolve(Number.isFinite(d) ? d : 0);
    };
    video.onerror = () => { URL.revokeObjectURL(url); reject(new Error('Could not read that video file.')); };
    video.src = url;
  });
}

function ClipBox({
  kind,
  clip,
  notAllowed,
  busy,
  onPick,
  onDelete,
}: {
  kind: 'intro' | 'outro';
  clip: BrandClip | null;
  notAllowed: boolean;
  busy: boolean;
  onPick: () => void;
  onDelete: () => void;
}) {
  const label = kind === 'intro' ? 'Intro' : 'Outro';
  /** The clip file needs the Bearer token, which a <video> tag
   *  cannot send — so fetch the bytes with the token and preview
   *  from a blob URL. Revoked when the clip changes or this unmounts. */
  const [videoSrc, setVideoSrc] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    let objectUrl: string | null = null;
    setVideoSrc(null);
    if (clip?.url) {
      brandFileObjectUrl(clip.url)
        .then((u) => { if (alive) { objectUrl = u; setVideoSrc(u); } })
        .catch(() => { if (alive) setVideoSrc(null); });
    }
    return () => { alive = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [clip?.url]);
  return (
    <div className="rounded-lg border border-[var(--ss-line)] p-4">
      <p className="text-sm font-medium">{label}</p>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        {kind === 'intro'
          ? 'Plays at the start of every rendered clip.'
          : 'Plays at the end of every rendered clip.'}
      </p>
      {clip ? (
        <div className="mt-3">
          {/* eslint-disable-next-line jsx-a11y/media-has-caption */}
          <video src={videoSrc ?? undefined} controls className="w-full rounded-lg bg-black" preload="metadata" />
          <p className="mt-2 text-sm text-[var(--ss-muted)]">Length: {clip.duration.toFixed(1)} seconds (max 5 seconds).</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" className="btn-outline justify-center" disabled={busy} onClick={onPick}>Replace {label.toLowerCase()}</button>
            <button type="button" className="btn-outline justify-center" disabled={busy} onClick={onDelete}>Remove {label.toLowerCase()}</button>
          </div>
        </div>
      ) : (
        <div className="mt-3">
          <button type="button" className="btn-brand justify-center" disabled={busy || notAllowed} onClick={onPick}>
            Upload {label.toLowerCase()}
          </button>
          <p className="mt-2 text-xs text-[var(--ss-faint)]">MP4 or MOV, at most 5 seconds long.</p>
        </div>
      )}
    </div>
  );
}

/** Intro / outro — a clip of at most 5 s, added to every rendered
 *  clip. Changing it only re-renders; nothing else changes. */
export default function BrandKitIntroOutroUploader({
  intro,
  outro,
  introOutroAllowed,
  onIntroChange,
  onOutroChange,
}: {
  intro: BrandClip | null;
  outro: BrandClip | null;
  introOutroAllowed: boolean;
  onIntroChange: (clip: BrandClip | null) => void;
  onOutroChange: (clip: BrandClip | null) => void;
}) {
  const introRef = useRef<HTMLInputElement>(null);
  const outroRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function handleFile(kind: 'intro' | 'outro', file: File | undefined) {
    if (!file) return;
    setError(''); setMessage('');
    if (!['video/mp4', 'video/quicktime'].includes(file.type) && !/\.(mp4|mov)$/i.test(file.name)) {
      setError('That file is not a video. Upload an MP4 or MOV clip.');
      return;
    }
    let duration = 0;
    try {
      duration = await probeDuration(file);
    } catch {
      setError('Could not read that video file. Try another one.');
      return;
    }
    if (duration > MAX_SECONDS) {
      setError(`That clip is ${duration.toFixed(1)} seconds long. Intros and outros must be 5 seconds or shorter.`);
      return;
    }
    setBusy(true);
    try {
      const saved = kind === 'intro' ? await uploadIntro(file) : await uploadOutro(file);
      if (kind === 'intro') onIntroChange(saved); else onOutroChange(saved);
      setMessage(`${kind === 'intro' ? 'Intro' : 'Outro'} uploaded — ${saved.duration.toFixed(1)} seconds.`);
    } catch (e) {
      if (e instanceof BrandKitError && e.status === 401) window.location.href = '/login';
      setError(e instanceof Error ? e.message : 'Could not upload the clip. Try again.');
    }
    setBusy(false);
  }

  async function handleDelete(kind: 'intro' | 'outro') {
    if (!window.confirm(`Remove the ${kind}? New clips will not include it.`)) return;
    setError(''); setMessage('');
    setBusy(true);
    try {
      if (kind === 'intro') { await deleteIntro(); onIntroChange(null); }
      else { await deleteOutro(); onOutroChange(null); }
      setMessage(`${kind === 'intro' ? 'Intro' : 'Outro'} removed.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not remove the clip.');
    }
    setBusy(false);
  }

  return (
    <div>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Added to the start and end of every rendered clip. Changing your intro or outro
        only re-renders — your clips, captions and templates stay as they are.
      </p>
      {!introOutroAllowed && (
        <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          Your plan does not include intro and outro clips.{' '}
          <Link href="/dashboard/upgrade" className="font-semibold underline">Upgrade</Link>{' '}
          to add them to every clip.
        </p>
      )}

      <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
        <ClipBox kind="intro" clip={intro} notAllowed={!introOutroAllowed} busy={busy}
          onPick={() => introRef.current?.click()} onDelete={() => void handleDelete('intro')} />
        <ClipBox kind="outro" clip={outro} notAllowed={!introOutroAllowed} busy={busy}
          onPick={() => outroRef.current?.click()} onDelete={() => void handleDelete('outro')} />
      </div>

      <input ref={introRef} type="file" accept="video/mp4,video/quicktime,.mp4,.mov" className="hidden"
        onChange={(e) => { void handleFile('intro', e.target.files?.[0]); e.target.value = ''; }} />
      <input ref={outroRef} type="file" accept="video/mp4,video/quicktime,.mp4,.mov" className="hidden"
        onChange={(e) => { void handleFile('outro', e.target.files?.[0]); e.target.value = ''; }} />

      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
    </div>
  );
}

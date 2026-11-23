'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import CaptionLanguageSelector from '@/components/CaptionLanguageSelector';
import LiveProgress from '@/components/LiveProgress';
import RatioPicker from '@/components/RatioPicker';
import { analyzeProject, captionAllowedForPlan, combineClips, createDemoJob, deleteProject, downloadWithAuth, facebookStatus, fetchAnalysis, fetchClipRatio, fetchClips, fetchCombined, fetchMediaBlob, fetchPlans, fetchProject, instagramAccounts, publishClipToFacebook, publishClipToInstagram, publishClipToTiktok, publishClipToYoutube, renderProject, reorderClips, retentionLabel, saveClipCaption, setClipDuration, setClipRatio, tiktokStatus, trimClip, updateHighlights, updateProjectName, updateProjectRetention, type CombinedVideo, type HighlightClip, type InstagramAccount, type JobProgress, type Plan, type Project, type ProjectAnalysis, type RenderedClip } from '@/lib/api';

export default function ProjectPage({ params }: { params: { id: string } }) {
  const id = params.id;
  const router = useRouter();
  const [project, setProject] = useState<Project | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [choice, setChoice] = useState<string>('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [captionLang, setCaptionLang] = useState('en');
  const [captionText, setCaptionText] = useState('');
  const [captionMessage, setCaptionMessage] = useState('');
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobError, setJobError] = useState('');
  const [ratio, setRatio] = useState('9:16');
  const [ratioMessage, setRatioMessage] = useState('');
  const [newName, setNewName] = useState('');
  const [renameMessage, setRenameMessage] = useState('');
  const [analysis, setAnalysis] = useState<ProjectAnalysis | null>(null);
  const [analysisJob, setAnalysisJob] = useState<JobProgress | null>(null);
  const [analysisMessage, setAnalysisMessage] = useState('');
  const [clipMax, setClipMax] = useState(60);
  const [clipMaxMessage, setClipMaxMessage] = useState('');
  const [selectedIdx, setSelectedIdx] = useState<number[]>([]);
  const [highlightSort, setHighlightSort] = useState<'score' | 'time'>('score');
  const [showTranscript, setShowTranscript] = useState(false);
  const [customStart, setCustomStart] = useState('');
  const [customEnd, setCustomEnd] = useState('');
  const [customTitle, setCustomTitle] = useState('');
  const [renderJob, setRenderJob] = useState<JobProgress | null>(null);
  const [renderMessage, setRenderMessage] = useState('');
  const [clips, setClips] = useState<RenderedClip[]>([]);
  const [previewIdx, setPreviewIdx] = useState(0);
  const [trimJob, setTrimJob] = useState<JobProgress | null>(null);
  const [trimMessage, setTrimMessage] = useState('');
  const [trimStart, setTrimStart] = useState('');
  const [trimEnd, setTrimEnd] = useState('');
  const [combined, setCombined] = useState<CombinedVideo[]>([]);
  const [combineJob, setCombineJob] = useState<JobProgress | null>(null);
  const [combineMessage, setCombineMessage] = useState('');
  const [combineTitle, setCombineTitle] = useState('');
  const [combineSelected, setCombineSelected] = useState<string[]>([]);
  const [publishMessage, setPublishMessage] = useState('');
  const [publishingId, setPublishingId] = useState<string | null>(null);
  const [publishForm, setPublishForm] = useState<{ clipId: string; platform: 'instagram' | 'facebook' | 'tiktok' } | null>(null);
  const [igAccounts, setIgAccounts] = useState<InstagramAccount[]>([]);
  const [igAccountId, setIgAccountId] = useState('');
  const [igCaption, setIgCaption] = useState('');
  const [fbPages, setFbPages] = useState<{ id: string; name: string }[]>([]);
  const [fbConnected, setFbConnected] = useState(false);
  const [fbDestination, setFbDestination] = useState('personal');
  const [fbCaption, setFbCaption] = useState('');
  const [ttTitle, setTtTitle] = useState('');
  const [ttPrivacy, setTtPrivacy] = useState('SELF_ONLY');
  const [ttConnected, setTtConnected] = useState(false);
  const [ttClientConfigured, setTtClientConfigured] = useState(false);
  // Media is gated like everything else, and <video>/<a> cannot send an
  // Authorization header — so previews and downloads load through the
  // session token as blob URLs (fetchMediaBlob / downloadWithAuth).
  const [previewUrl, setPreviewUrl] = useState('');
  const [previewLoading, setPreviewLoading] = useState(false);
  const [combinedUrls, setCombinedUrls] = useState<Record<string, string>>({});
  const [downloading, setDownloading] = useState<string | null>(null);

  // Preview player: load the selected clip as a blob URL.
  useEffect(() => {
    const clip = clips[previewIdx];
    if (!clip) { setPreviewUrl(''); return; }
    let alive = true;
    setPreviewLoading(true);
    fetchMediaBlob(clip.video_url)
      .then((url) => { if (alive) { setPreviewUrl(url); setPreviewLoading(false); } })
      .catch(() => { if (alive) { setPreviewUrl(''); setPreviewLoading(false); } });
    return () => { alive = false; setPreviewUrl((u) => { if (u) URL.revokeObjectURL(u); return ''; }); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clips, previewIdx]);

  // Combined videos: load each one's blob URL once.
  useEffect(() => {
    let alive = true;
    combined.forEach((v) => {
      if (combinedUrls[v.id]) return;
      fetchMediaBlob(v.video_url)
        .then((url) => { if (alive) setCombinedUrls((m) => ({ ...m, [v.id]: url })); })
        .catch(() => {});
    });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [combined]);

  async function downloadFile(path: string, filename: string) {
    setDownloading(filename);
    try { await downloadWithAuth(path, filename); }
    catch (e) { setError(e instanceof Error ? e.message : 'Download failed.'); }
    setDownloading(null);
  }

  function safeName(title: string, ext: string): string {
    return `${title.replace(/[^A-Za-z0-9._-]+/g, '_').slice(0, 80) || 'clip'}.${ext}`;
  }

  function fmtTime(sec: number) {
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  async function saveClipDuration(seconds: number) {
    if (!project) return;
    setBusy(true); setClipMaxMessage('');
    try {
      const saved = await setClipDuration(project.id, seconds);
      setClipMax(saved.max_clip_sec);
      setClipMaxMessage(`Clip length set to ${saved.max_clip_sec}s — the next analysis picks highlights at this length, and renders never exceed it.`);
    } catch (e) { setClipMaxMessage(e instanceof Error ? e.message : 'Could not set the clip length.'); }
    setBusy(false);
  }

  async function startAnalysis() {
    if (!project) return;
    setBusy(true); setAnalysisMessage('');
    try {
      const res = await analyzeProject(project.id);
      setAnalysisJob(res.job);
      setAnalysisMessage('Analysis queued — transcription is running.');
    } catch (e) { setAnalysisMessage(e instanceof Error ? e.message : 'Could not start analysis.'); }
    setBusy(false);
  }

  async function saveSelection() {
    if (!project || !analysis) return;
    setBusy(true); setAnalysisMessage('');
    try {
      const chosen = selectedIdx.map((i) => analysis.highlights[i]).filter(Boolean);
      const saved = await updateHighlights(project.id, chosen);
      setAnalysis({ ...analysis, selected: saved.selected });
      setAnalysisMessage(`Saved ${saved.selected.length} clip${saved.selected.length === 1 ? '' : 's'} — these are the ones Phase 4 will render.`);
    } catch (e) { setAnalysisMessage(e instanceof Error ? e.message : 'Could not save clips.'); }
    setBusy(false);
  }

  function addCustomClip() {
    if (!analysis) return;
    const start = Number(customStart);
    const end = Number(customEnd);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
      setAnalysisMessage('Enter a valid clip: end time after start time, both in seconds.');
      return;
    }
    const clip: HighlightClip = { start, end, title: customTitle.trim() || 'My clip' };
    setAnalysis({ ...analysis, highlights: [...analysis.highlights, clip], selected: [...analysis.selected, clip] });
    setSelectedIdx([...selectedIdx, analysis.highlights.length]);
    setCustomStart(''); setCustomEnd(''); setCustomTitle('');
  }

  // Poll the analysis job until it finishes, then load the result.
  useEffect(() => {
    if (!analysisJob || analysisJob.status === 'done' || analysisJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(analysisJob.id);
        setAnalysisJob(j);
        if (j.status === 'done') {
          const a = await fetchAnalysis(id);
          setAnalysis(a);
          setSelectedIdx(a.highlights.map((_, i) => i));
          setAnalysisMessage(a.highlights.length > 0
            ? `Analysis complete — ${a.highlights.length} highlights found.`
            : 'Transcript is ready. AI highlights are not set up yet — pick your own clips below.');
        } else if (j.status === 'failed') {
          setAnalysisMessage(j.error ? `Analysis failed: ${j.error}` : 'Analysis failed.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [analysisJob, id]);

  async function startRender() {
    if (!project || !analysis) return;
    setBusy(true); setRenderMessage('');
    try {
      const res = await renderProject(project.id, { ratio_id: ratio, caption_code: captionLang });
      setRenderJob(res.job);
      setRenderMessage(`Render queued — ${res.clips.length} clip${res.clips.length === 1 ? '' : 's'} in ${ratio}, captions in ${captionLang}.${res.estimated_minutes != null ? ` Estimated cost: ${res.estimated_minutes} minutes${res.quality ? ` at ${res.quality.output_label}` : ''}.` : ''}`);
    } catch (e) { setRenderMessage(e instanceof Error ? e.message : 'Could not start the render.'); }
    setBusy(false);
  }

  // Poll the render job until it finishes, then load the rendered clips.
  useEffect(() => {
    if (!renderJob || renderJob.status === 'done' || renderJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(renderJob.id);
        setRenderJob(j);
        if (j.status === 'done') {
          const c = await fetchClips(id);
          setClips(c);
          setPreviewIdx(0);
          if (c.length > 0) { setTrimStart(String(c[0].start)); setTrimEnd(String(c[0].end)); }
          setRenderMessage(j.message ?? `Rendered ${c.length} clip${c.length === 1 ? '' : 's'}.`);
        } else if (j.status === 'failed') {
          setRenderMessage(j.error ? `Render failed: ${j.error}` : 'Render failed.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [renderJob, id]);

  // Phase 5: preview player selection + trim + reorder.
  function selectPreview(i: number) {
    if (i < 0 || i >= clips.length) return;
    setPreviewIdx(i);
    setTrimStart(String(clips[i].start));
    setTrimEnd(String(clips[i].end));
    setTrimMessage('');
  }

  async function startTrim() {
    const clip = clips[previewIdx];
    if (!clip) return;
    const start = Number(trimStart);
    const end = Number(trimEnd);
    if (!Number.isFinite(start) || !Number.isFinite(end)) {
      setTrimMessage('Enter a start and end time in seconds.');
      return;
    }
    setBusy(true); setTrimMessage('');
    try {
      const res = await trimClip(clip.id, { start, end });
      setTrimJob(res.job);
      setTrimMessage(`Trim queued — re-rendering '${clip.title}' from ${start}s to ${end}s.`);
    } catch (e) { setTrimMessage(e instanceof Error ? e.message : 'Could not start the trim.'); }
    setBusy(false);
  }

  // Poll the trim job until it finishes, then reload the clips.
  useEffect(() => {
    if (!trimJob || trimJob.status === 'done' || trimJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(trimJob.id);
        setTrimJob(j);
        if (j.status === 'done') {
          const c = await fetchClips(id);
          setClips(c);
          setTrimMessage(j.message ?? 'Trimmed.');
        } else if (j.status === 'failed') {
          setTrimMessage(j.error ? `Trim failed: ${j.error}` : 'Trim failed — the original clip is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [trimJob, id]);

  // Clip combiner — join the picked clips into one video, in list order.
  function toggleCombine(id: string) {
    setCombineSelected((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]);
  }

  async function startCombine() {
    if (!project) return;
    const ids = clips.filter((c) => combineSelected.includes(c.id)).map((c) => c.id);
    if (ids.length < 2) {
      setCombineMessage('Pick at least 2 clips to combine — tick the boxes on the clips above.');
      return;
    }
    setBusy(true); setCombineMessage('');
    try {
      const res = await combineClips(project.id, { clip_ids: ids, title: combineTitle.trim() || undefined });
      setCombineJob(res.job);
      setCombineMessage(`Combine queued — joining ${ids.length} clips into one video.`);
    } catch (e) { setCombineMessage(e instanceof Error ? e.message : 'Could not start the combine.'); }
    setBusy(false);
  }

  async function publishClip(clip: RenderedClip) {
    setPublishingId(clip.id); setPublishMessage('');
    try {
      const res = await publishClipToYoutube(clip.id, { title: clip.title, privacy: 'private' });
      setPublishMessage(`Published as private: ${res.url} — flip it public on YouTube when you are ready.`);
    } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not publish this clip.'); }
    setPublishingId(null);
  }

  async function openPublishForm(clip: RenderedClip, platform: 'instagram' | 'facebook' | 'tiktok') {
    setPublishForm({ clipId: clip.id, platform }); setPublishMessage('');
    if (platform === 'instagram') {
      setIgCaption(clip.title);
      try {
        const res = await instagramAccounts();
        setIgAccounts(res.accounts);
        // Default to @hmkrfilms when it is linked, else the first account.
        const hmkr = res.accounts.find((a) => a.username === 'hmkrfilms');
        setIgAccountId(hmkr ? hmkr.user_fbid : (res.accounts[0]?.user_fbid ?? ''));
        if (!res.connected) setPublishMessage('No Instagram account is linked — link one in Meta Accounts Center first.');
      } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not check Instagram accounts.'); }
    } else if (platform === 'tiktok') {
      setTtTitle(clip.title);
      setTtPrivacy('SELF_ONLY');
      try {
        const res = await tiktokStatus();
        setTtConnected(res.connected);
        setTtClientConfigured(res.client_configured);
        if (!res.client_configured) setPublishMessage('TikTok is not set up yet — the admin needs to add the TikTok client key + secret in the admin panel first.');
        else if (!res.connected) setPublishMessage('No TikTok account is connected — connect the TikTok account in the admin panel first.');
      } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not check TikTok status.'); }
    } else {
      setFbCaption(clip.title);
      try {
        const res = await facebookStatus();
        setFbConnected(res.connected);
        setFbPages(res.pages);
        setFbDestination('personal');
        if (!res.connected) setPublishMessage('No Facebook account is linked — link it in Meta Accounts Center first.');
      } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not check Facebook status.'); }
    }
  }

  async function submitPublishForm(clip: RenderedClip) {
    if (!publishForm) return;
    setPublishingId(clip.id); setPublishMessage('');
    try {
      if (publishForm.platform === 'instagram') {
        const res = await publishClipToInstagram(clip.id, { account_id: igAccountId, caption: igCaption });
        setPublishMessage(res.url ? `Posted as a Reel to @${res.username}: ${res.url}` : `Posted as a Reel to @${res.username}.`);
      } else if (publishForm.platform === 'tiktok') {
        const res = await publishClipToTiktok(clip.id, { title: ttTitle, privacy: ttPrivacy });
        if (res.status === 'published') setPublishMessage(res.url ? `Posted to TikTok: ${res.url}` : 'Posted to TikTok.');
        else if (res.status === 'processing') setPublishMessage(`Sent to TikTok — it is still processing on TikTok's side (publish id ${res.publish_id}). Check TikTok for the finished post.`);
        else setPublishMessage(`TikTok did not publish it (status: ${res.status}).`);
      } else {
        const res = await publishClipToFacebook(clip.id, { destination: fbDestination, caption: fbCaption });
        setPublishMessage(res.url ? `Posted as a Reel to ${res.destination}: ${res.url}` : `Posted as a Reel to ${res.destination}${res.processing ? ' — Facebook is still processing the video.' : '.'}`);
      }
      setPublishForm(null);
    } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not publish this clip.'); }
    setPublishingId(null);
  }

  // Poll the combine job until it finishes, then load the combined videos.
  useEffect(() => {
    if (!combineJob || combineJob.status === 'done' || combineJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(combineJob.id);
        setCombineJob(j);
        if (j.status === 'done') {
          const v = await fetchCombined(id);
          setCombined(v);
          setCombineSelected([]);
          setCombineMessage(j.message ?? 'Combined video ready.');
        } else if (j.status === 'failed') {
          setCombineMessage(j.error ? `Combine failed: ${j.error}` : 'Combine failed — your clips are unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [combineJob, id]);

  async function moveClip(i: number, dir: -1 | 1) {
    if (!project) return;
    const j = i + dir;
    if (j < 0 || j >= clips.length) return;
    const ids = clips.map((c) => c.id);
    [ids[i], ids[j]] = [ids[j], ids[i]];
    setBusy(true); setTrimMessage('');
    try {
      const ordered = await reorderClips(project.id, ids);
      setClips(ordered);
      setPreviewIdx(j);
      setTrimMessage('Order saved.');
    } catch (e) { setTrimMessage(e instanceof Error ? e.message : 'Could not reorder clips.'); }
    setBusy(false);
  }

  async function saveName() {
    if (!project || !newName.trim()) return;
    setBusy(true); setError(''); setRenameMessage('');
    try {
      const updated = await updateProjectName(project.id, newName.trim());
      setProject(updated);
      setRenameMessage('Project renamed.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not rename project.'); }
    setBusy(false);
  }

  async function saveRatio(next: string) {
    if (!project) return;
    setBusy(true); setError(''); setRatioMessage('');
    try {
      const saved = await setClipRatio(project.id, next, project.plan_slug);
      setRatio(saved.ratio);
      setRatioMessage(`Ratio set to ${saved.ratio} ${saved.label} (${saved.width}×${saved.height}). Clips will render in this ratio.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not save ratio.'); }
    setBusy(false);
  }

  async function startDemoJob() {
    if (!project) return;
    setBusy(true); setJobError('');
    try {
      const job = await createDemoJob(project.name, project.id, 900, 500);
      setJobId(job.id);
    } catch (e) { setJobError(e instanceof Error ? e.message : 'Could not start the demo job.'); }
    setBusy(false);
  }

  async function saveCaption() {
    if (!captionText.trim()) { setError('Enter caption text first.'); return; }
    setBusy(true); setError(''); setCaptionMessage('');
    try {
      const track = await saveClipCaption(project!.id, captionLang, captionText.trim());
      setCaptionMessage(`Caption saved in ${track.language_name} (${track.language}) — it will render with ${track.font_family}, so the script shows correctly.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not save caption.'); }
    setBusy(false);
  }

  useEffect(() => {
    (async () => {
      // `p` is scoped to the first try below, so keep the fetched
      // project in an effect-scoped variable for the analysis block.
      let fetched: Project | null = null;
      try {
        const [p, plans] = await Promise.all([fetchProject(id), fetchPlans()]);
        fetched = p;
        setProject(p);
        setPlan(plans.find((x) => x.slug === p.plan_slug) ?? null);
        setChoice(p.retention_days === null ? 'null' : String(p.retention_days));
        setNewName(p.name);
        // A real upload job (Phase 2) shows its live progress here —
        // the demo button below is only for projects without one.
        if (p.job_id) setJobId(p.job_id);
      } catch (e) { setError(e instanceof Error ? e.message : 'Could not load this project.'); }
      try { setRatio((await fetchClipRatio(id)).ratio); } catch { setRatio('9:16'); }
      try {
        const a = await fetchAnalysis(id);
        setAnalysis(a);
        setClipMax(fetched?.max_clip_sec ?? a.max_clip_sec ?? 60);
        setSelectedIdx(a.highlights.map((_, i) => i));
        // Default captions to the video's own language when the plan
        // allows it — otherwise English (Starter is English-only).
        const lang = (a.language || 'en').toLowerCase();
        setCaptionLang(captionAllowedForPlan(lang, fetched?.plan_slug ?? 'starter') ? lang : 'en');
      } catch { /* no analysis yet — the Analyse button below starts one */ }
      try {
        const c = await fetchClips(id);
        setClips(c);
        if (c.length > 0) { setTrimStart(String(c[0].start)); setTrimEnd(String(c[0].end)); }
      } catch { /* no clips rendered yet */ }
      try { setCombined(await fetchCombined(id)); } catch { /* no combined videos yet */ }
    })();
  }, [id]);

  // Poll the upload/validation job until the video is ready, then
  // refetch the project — otherwise a project opened while validation
  // was still running never shows the Analyse button (the page only
  // fetched the project once, while it was still "validating").
  useEffect(() => {
    if (!jobId) return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(jobId);
        if (j.status === 'done' || j.status === 'failed') {
          clearInterval(t);
          if (j.status === 'done') {
            const p = await fetchProject(id);
            setProject(p);
          }
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [jobId, id]);

  async function saveRetention() {
    if (!project) return;
    const days = choice === 'null' ? null : Number(choice);
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await updateProjectRetention(project.id, days);
      setProject(updated);
      setMessage(days === null ? 'Retention set to Permanent — this project will never auto-delete. You can still delete it anytime.' : `Retention set to ${days} days.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not save retention.'); }
    setBusy(false);
  }

  async function remove() {
    if (!project) return;
    setBusy(true); setError('');
    try {
      const detail = await deleteProject(project.id);
      setMessage(detail);
      router.push('/dashboard');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not delete project.'); setBusy(false); }
  }

  if (error && !project) return <div className="card p-6"><p role="alert" className="text-red-300">{error}</p><p className="mt-2 text-sm text-gray-400">Try the demo project: /dashboard/projects/demo</p></div>;
  if (!project) return <div className="card p-6"><p className="text-gray-400">Loading project…</p></div>;

  return (
    <div>
      <h1 className="text-2xl font-bold md:text-3xl">{project.name}</h1>
      <p className="mt-1 text-gray-400">Status: {project.status} · Plan: {plan?.name ?? project.plan_slug}</p>

      <div className="card mt-6 p-6">
        <h2 className="text-lg font-semibold">Source video</h2>
        {project.original_filename ? (
          <div className="mt-2 text-sm text-gray-300">
            <p>File: {project.original_filename}{project.mime ? ` (${project.mime})` : ''}</p>
            <p className="mt-1">
              {project.duration_sec != null ? `Length: ${Math.round(project.duration_sec)}s` : 'Length: —'}
              {project.width && project.height ? ` · ${project.width}×${project.height}` : ''}
              {project.size_bytes != null ? ` · ${(project.size_bytes / (1024 * 1024)).toFixed(1)} MB` : ''}
              {project.storage_backend ? ` · stored on ${project.storage_backend}` : ''}
            </p>
            <button className="mt-2 inline-block text-sm font-medium text-violet-300 underline" onClick={() => downloadFile(`/api/projects/${project.id}/download`, safeName(project.original_filename || project.name || 'original', 'mp4'))} disabled={downloading !== null}>
              {downloading ? 'Downloading…' : 'Download original video'}
            </button>
          </div>
        ) : (
          <p className="mt-2 text-sm text-gray-400">No video uploaded for this project yet — upload one from the dashboard.</p>
        )}
        <div className="mt-4 flex flex-col gap-3 sm:flex-row">
          <input
            type="text"
            value={newName}
            maxLength={200}
            onChange={(e) => setNewName(e.target.value)}
            aria-label="Project name"
            className="input flex-1"
          />
          <button className="btn-primary justify-center" onClick={saveName} disabled={busy}>{busy ? 'Saving…' : 'Rename project'}</button>
        </div>
        {renameMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{renameMessage}</p>}
      </div>

      <div className="mt-6">
        {jobId ? (
          <LiveProgress jobId={jobId} downloadHref={`/dashboard/projects/${project.id}`} />
        ) : (
          <div className="card p-6">
            <h2 className="text-lg font-semibold">Live progress</h2>
            <p className="mt-2 text-sm text-gray-400">While a video processes you see every real stage live — uploading, transcribing, AI finding highlights, rendering, subtitles — with the true percent, elapsed time and estimated time left. The percent only moves when real work finishes; it is never a fake timer.</p>
            <button className="btn-primary mt-4 justify-center" onClick={startDemoJob} disabled={busy}>{busy ? 'Starting…' : 'Start a live demo job'}</button>
            {jobError && <p role="alert" className="mt-3 text-sm text-red-300">{jobError}</p>}
          </div>
        )}
      </div>

      <div className="card mt-6 p-6">
        <h2 className="text-lg font-semibold">Transcript &amp; highlights</h2>
        {project.original_filename && (project.status === 'ready' || project.status === 'analysed') && (
          <div className="mt-4 rounded-lg border border-white/10 p-4">
            <p className="text-sm font-medium">Clip length — max seconds per clip</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {[15, 30, 60, 90, 120, 180].map((s) => (
                <button key={s} type="button" onClick={() => saveClipDuration(s)} disabled={busy}
                  className={`rounded-full border px-3 py-1 text-sm ${clipMax === s ? 'border-violet-400/60 bg-violet-500/15 text-violet-200' : 'border-white/10 text-gray-400'}`}>{s}s</button>
              ))}
            </div>
            {analysis?.recommended_max_clip_sec != null && analysis?.recommended_reason && (
              <p className="mt-2 text-sm text-gray-300">Recommended for best accuracy: <strong>{analysis.recommended_max_clip_sec}s</strong> — {analysis.recommended_reason}</p>
            )}
            {analysis && (
              <button className="btn-ghost mt-3 justify-center" onClick={startAnalysis} disabled={busy}>Re-analyse at {clipMax}s</button>
            )}
            {clipMaxMessage && <p role="status" className="mt-2 text-sm text-green-300">{clipMaxMessage}</p>}
            <p className="mt-2 text-xs text-gray-500">Changing the length and re-analysing re-picks highlights at the new length. Renders never exceed it — a saved clip longer than the max is refused, not silently cut.</p>
          </div>
        )}
        {!project.original_filename ? (
          <p className="mt-2 text-sm text-gray-400">Upload a video first — analysis starts from the uploaded file.</p>
        ) : project.status !== 'ready' && project.status !== 'analysed' ? (
          <p className="mt-2 text-sm text-gray-400">The video is still being checked — analysis unlocks once it is ready.</p>
        ) : !analysis && !analysisJob ? (
          <div>
            <p className="mt-2 text-sm text-gray-400">Transcription runs on this server and is free. It detects the language from the audio itself — Telugu, Hindi, English and more — and then AI finds the best moments as highlight clips. You pick the final clips; nothing renders until you choose.</p>
            <button className="btn-primary mt-4 justify-center" onClick={startAnalysis} disabled={busy}>{busy ? 'Starting…' : 'Analyse this video'}</button>
          </div>
        ) : analysisJob && analysisJob.status !== 'done' && analysisJob.status !== 'failed' ? (
          <div>
            <LiveProgress jobId={analysisJob.id} downloadHref={`/dashboard/projects/${project.id}`} />
          </div>
        ) : analysis ? (
          <div>
            <p className="mt-2 text-sm text-gray-300">
              Language: <strong>{analysis.language}</strong>
              {analysis.ai_status === 'not_configured' && <> · AI highlights are not set up yet — the transcript below is ready, and you can pick your own clips.</>}
              {analysis.ai_status === 'configured' && analysis.highlights.length > 0 && <> · {analysis.highlights.length} AI highlights found (max {analysis.max_clips} on your plan).</>}
            </p>
            {analysis.ai_error && <p role="alert" className="mt-2 text-sm text-amber-300">AI highlights failed: {analysis.ai_error} — the transcript is still ready below.</p>}
            {analysis.highlights.length > 0 && (
              <div className="mt-4 space-y-2">
                {analysis.highlights.some((c) => c.score != null) && (
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-gray-400">Sort:</span>
                    <button className={`rounded-full border px-3 py-1 ${highlightSort === 'score' ? 'border-violet-400/60 bg-violet-500/15 text-violet-200' : 'border-white/10 text-gray-400'}`} onClick={() => setHighlightSort('score')}>Best first (viral score)</button>
                    <button className={`rounded-full border px-3 py-1 ${highlightSort === 'time' ? 'border-violet-400/60 bg-violet-500/15 text-violet-200' : 'border-white/10 text-gray-400'}`} onClick={() => setHighlightSort('time')}>In video order</button>
                  </div>
                )}
                {analysis.highlights
                  .map((clip, orig) => ({ clip, orig }))
                  .sort((a, b) => highlightSort === 'score'
                    ? (b.clip.score ?? -1) - (a.clip.score ?? -1) || a.clip.start - b.clip.start
                    : a.clip.start - b.clip.start)
                  .map(({ clip, orig: i }) => (
                  <label key={i} className="flex items-start gap-3 rounded-lg border border-white/10 p-3 text-sm">
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={selectedIdx.includes(i)}
                      onChange={(e) => setSelectedIdx(e.target.checked ? [...selectedIdx, i] : selectedIdx.filter((x) => x !== i))}
                    />
                    <span>
                      <span className="font-medium">{clip.title}</span>
                      {clip.score != null && (
                        <span className={`ml-2 inline-block rounded-full border px-2 py-0.5 text-xs font-semibold ${clip.score >= 90 ? 'border-violet-400/50 bg-violet-500/15 text-violet-200' : clip.score >= 70 ? 'border-green-400/50 bg-green-500/15 text-green-200' : clip.score >= 50 ? 'border-amber-400/50 bg-amber-500/15 text-amber-200' : 'border-white/10 bg-white/5 text-gray-400'}`}>Viral score {clip.score}</span>
                      )}
                      <span className="text-gray-400"> · {fmtTime(clip.start)}–{fmtTime(clip.end)}</span>
                      {clip.reason && <span className="block text-xs text-gray-500">{clip.reason}</span>}
                      {clip.score_reason && <span className="block text-xs text-gray-500">Why this score: {clip.score_reason}</span>}
                      {clip.clamped && <span className="block text-xs text-amber-300">Shortened to fit your {analysis.max_clip_sec ?? clipMax}s max clip length.</span>}
                    </span>
                  </label>
                ))}
              </div>
            )}
            <div className="mt-4 flex flex-col gap-2 sm:flex-row">
              <input type="number" min={0} step="0.5" value={customStart} onChange={(e) => setCustomStart(e.target.value)} placeholder="Start (seconds)" aria-label="Clip start in seconds" className="input flex-1" />
              <input type="number" min={0} step="0.5" value={customEnd} onChange={(e) => setCustomEnd(e.target.value)} placeholder="End (seconds)" aria-label="Clip end in seconds" className="input flex-1" />
              <input type="text" value={customTitle} onChange={(e) => setCustomTitle(e.target.value)} placeholder="Title (optional)" aria-label="Clip title" className="input flex-1" />
              <button className="btn-ghost justify-center" onClick={addCustomClip}>Add my own clip</button>
            </div>
            <button className="btn-primary mt-4 justify-center" onClick={saveSelection} disabled={busy}>{busy ? 'Saving…' : `Save ${selectedIdx.length} selected clip${selectedIdx.length === 1 ? '' : 's'}`}</button>
            <button className="btn-ghost ml-3 mt-4" onClick={() => setShowTranscript(!showTranscript)}>{showTranscript ? 'Hide transcript' : 'Show transcript'}</button>
            {showTranscript && (
              <div className="mt-4 max-h-64 overflow-y-auto rounded-lg border border-white/10 p-3 text-sm text-gray-300">
                {analysis.segments.map((s, i) => (
                  <p key={i} className="mb-2"><span className="text-violet-300">{fmtTime(s.start)}</span> {s.text}</p>
                ))}
                {analysis.segments.length === 0 && <p className="text-gray-500">No speech detected in this video.</p>}
              </div>
            )}
          </div>
        ) : null}
        {analysisMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{analysisMessage}</p>}
        {analysisJob && analysisJob.status === 'failed' && (
          <button className="btn-primary mt-4 justify-center" onClick={startAnalysis} disabled={busy}>Try analysis again</button>
        )}
      </div>

      <div className="card mt-6 p-6">
        <h2 className="text-lg font-semibold">Video ratio</h2>
        <p className="mt-2 text-sm text-gray-400">Pick the frame your clips render in. The default is 9:16 — the vertical Shorts / Reels ratio — and you never have to change it. Wider ratios are unlocked by higher plans.</p>
        <div className="mt-4">
          <RatioPicker value={ratio} onChange={saveRatio} planSlug={project.plan_slug} />
        </div>
        {ratioMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{ratioMessage}</p>}
      </div>

      <div className="card mt-6 p-6">
        <h2 className="text-lg font-semibold">Storage &amp; retention</h2>
        <p className="mt-2 text-sm text-gray-300">
          Current: <strong>{retentionLabel(project.retention_days)}</strong>
          {project.expires_at ? <> · auto-deletes on {new Date(project.expires_at).toLocaleDateString()}</> : ' · never auto-deletes'}
        </p>
        <p className="mt-1 text-xs text-gray-500">Permanent means no auto-delete — the files stay until you delete the project or your account. The nightly cleanup job only deletes expired, non-permanent files.</p>
        {plan && (
          <div className="mt-4 flex flex-col gap-3 sm:flex-row">
            <select className="input flex-1" value={choice} onChange={(e) => setChoice(e.target.value)} aria-label="Retention period">
              {plan.retention_options.map((o) => (
                <option key={o === null ? 'null' : String(o)} value={o === null ? 'null' : String(o)}>{retentionLabel(o)}</option>
              ))}
            </select>
            <button className="btn-primary justify-center" onClick={saveRetention} disabled={busy}>{busy ? 'Saving…' : 'Save retention'}</button>
          </div>
        )}
        <p className="mt-2 text-xs text-gray-500">Your plan ({plan?.name ?? project.plan_slug}) allows: {plan ? plan.retention_options.map((o) => retentionLabel(o)).join(', ') : '—'}</p>
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      </div>

      <div className="card mt-4 p-6">
        <h2 className="text-lg font-semibold">Subtitles &amp; captions</h2>
        <p className="mt-2 text-sm text-gray-400">Pick a caption language — Telugu, Hindi, English, Tamil, Kannada, Marathi, Gujarati and many more. Captions burn into the video with that language&apos;s own font, so the script renders correctly and never turns into garbled boxes.</p>
        <div className="mt-4">
          <CaptionLanguageSelector value={captionLang} onChange={setCaptionLang} />
        </div>
        <label className="label mt-4" htmlFor="caption-text">Caption text</label>
        <textarea id="caption-text" className="input min-h-24" value={captionText} onChange={(e) => setCaptionText(e.target.value)} placeholder="Type or paste the caption text for this clip…" />
        <button className="btn-primary mt-3 justify-center" onClick={saveCaption} disabled={busy}>{busy ? 'Saving…' : 'Save caption track'}</button>
        {captionMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{captionMessage}</p>}
      </div>

      <div className="card mt-4 p-6">
        <h2 className="text-lg font-semibold">Render clips</h2>
        {!analysis ? (
          <p className="mt-2 text-sm text-gray-400">Analyse the video and save your clip selection first — rendering starts from the clips you picked above.</p>
        ) : (analysis.selected?.length ?? 0) === 0 ? (
          <p className="mt-2 text-sm text-gray-400">No clips selected yet — pick highlights above (or add your own clip) and save the selection, then render.</p>
        ) : renderJob && renderJob.status !== 'done' && renderJob.status !== 'failed' ? (
          <div className="mt-4">
            <LiveProgress jobId={renderJob.id} downloadHref={`/dashboard/projects/${project.id}`} />
          </div>
        ) : (
          <div>
            <p className="mt-2 text-sm text-gray-300">
              {analysis.selected.length} clip{analysis.selected.length === 1 ? '' : 's'} ready — {ratio} ({project.quality ? `${project.quality.output_label} output` : project.plan_slug === 'starter' ? '720p max' : project.plan_slug === 'creator' ? '1080p max' : 'up to 4K'} on your plan), captions in {captionLang}
              {plan?.watermark ? ' · watermark burned in' : ' · no watermark on your plan'}.
            </p>
            {project.quality && (
              <div className="mt-3 rounded-lg border border-violet-500/40 bg-violet-500/10 p-3 text-sm text-violet-200">
                <p>Source: {project.quality.source_label ?? 'detecting…'} · Output: {project.quality.output_label} ({project.quality.output_width}×{project.quality.output_height}) — never upscaled beyond your source.</p>
                <p className="mt-1">{project.quality.effective_minutes_text}.</p>
              </div>
            )}
            <button className="btn-primary mt-4 justify-center" onClick={startRender} disabled={busy}>{busy ? 'Starting…' : `Render ${analysis.selected.length} clip${analysis.selected.length === 1 ? '' : 's'}`}</button>
          </div>
        )}
        {renderMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{renderMessage}</p>}
        {renderJob && renderJob.status === 'failed' && (
          <button className="btn-primary mt-4 justify-center" onClick={startRender} disabled={busy}>Try rendering again</button>
        )}
        {clips.length > 0 && (
          <div className="mt-6 space-y-6">
            {/* Preview player — one big player for the selected clip. */}
            <div>
              <h3 className="text-base font-semibold">Preview</h3>
              <div className="mt-3 flex flex-col gap-4 sm:flex-row">
                {previewLoading ? (
                  <div className="flex h-80 w-44 shrink-0 items-center justify-center rounded-lg bg-black text-sm text-gray-400">Loading preview…</div>
                ) : (
                  <video
                    key={clips[previewIdx]?.id}
                    src={previewUrl || undefined}
                    controls playsInline preload="metadata"
                    className="h-80 w-44 shrink-0 rounded-lg bg-black object-cover"
                  />
                )}
                <div className="min-w-0 flex-1">
                  <p className="font-medium">{clips[previewIdx]?.title}</p>
                  <p className="mt-1 text-sm text-gray-400">
                    Clip {previewIdx + 1} of {clips.length} · {clips[previewIdx]?.width}×{clips[previewIdx]?.height} · {clips[previewIdx]?.duration_sec}s · {clips[previewIdx] ? (clips[previewIdx].size_bytes / 1024).toFixed(0) : 0} KB · {clips[previewIdx]?.ratio_label} · captions {clips[previewIdx]?.caption_code}{clips[previewIdx]?.watermark_on ? ' · watermarked' : ''}{clips[previewIdx]?.trimmed ? ` · trimmed (was ${clips[previewIdx].trimmed_from?.start}s–${clips[previewIdx].trimmed_from?.end}s)` : ''}
                  </p>
                  <div className="mt-3 flex gap-2">
                    <button className="btn-ghost" onClick={() => selectPreview(previewIdx - 1)} disabled={previewIdx === 0 || busy}>← Previous</button>
                    <button className="btn-ghost" onClick={() => selectPreview(previewIdx + 1)} disabled={previewIdx >= clips.length - 1 || busy}>Next →</button>
                  </div>
                  <p className="mt-3 text-xs text-gray-500">The preview plays the real rendered file — what you see is exactly what downloads.</p>
                </div>
              </div>
            </div>

            {/* Clip list — tap to preview, arrows to reorder. */}
            <div>
              <h3 className="text-base font-semibold">Clips — tap to preview, arrows to reorder</h3>
              <ul className="mt-3 space-y-2">
                {clips.map((c, i) => (
                  <li key={c.id} className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2 ${i === previewIdx ? 'border-violet-400/60 bg-violet-500/10' : 'border-white/10'}`}>
                    <input
                      type="checkbox"
                      className="h-4 w-4 shrink-0 accent-violet-500"
                      checked={combineSelected.includes(c.id)}
                      onChange={() => toggleCombine(c.id)}
                      aria-label={`Select ${c.title} for combining`}
                    />
                    <button className="min-w-0 flex-1 text-left" onClick={() => selectPreview(i)}>
                      <span className="block truncate text-sm font-medium">{i + 1}. {c.title}</span>
                      <span className="block text-xs text-gray-400">{c.start}s–{c.end}s · {c.duration_sec}s · {c.ratio_label}{c.score != null ? ` · Viral score ${c.score}` : ''}{c.face_found ? ' · Face-centred' : ''}</span>
                    </button>
                    <span className="flex shrink-0 gap-1">
                      <button className="btn-ghost !px-2 !py-1" onClick={() => moveClip(i, -1)} disabled={i === 0 || busy} aria-label={`Move ${c.title} up`}>↑</button>
                      <button className="btn-ghost !px-2 !py-1" onClick={() => moveClip(i, 1)} disabled={i >= clips.length - 1 || busy} aria-label={`Move ${c.title} down`}>↓</button>
                    </span>
                  </li>
                ))}
              </ul>
            </div>

            {/* Trim editor — re-renders the selected clip from the source. */}
            <div>
              <h3 className="text-base font-semibold">Trim “{clips[previewIdx]?.title}”</h3>
              <p className="mt-1 text-sm text-gray-400">Change the start and end (seconds in the original video) and re-render just this clip — same ratio, captions and watermark. A failed trim leaves the current clip untouched.</p>
              <div className="mt-3 flex flex-col gap-3 sm:flex-row">
                <div className="flex-1">
                  <label className="label" htmlFor="trim-start">Start (seconds)</label>
                  <input id="trim-start" type="number" min={0} step={0.1} className="input" value={trimStart} onChange={(e) => setTrimStart(e.target.value)} />
                </div>
                <div className="flex-1">
                  <label className="label" htmlFor="trim-end">End (seconds)</label>
                  <input id="trim-end" type="number" min={0} step={0.1} className="input" value={trimEnd} onChange={(e) => setTrimEnd(e.target.value)} />
                </div>
                <button className="btn-primary justify-center sm:self-end" onClick={startTrim} disabled={busy}>Trim &amp; re-render</button>
              </div>
              {trimJob && trimJob.status !== 'done' && trimJob.status !== 'failed' && (
                <div className="mt-4"><LiveProgress jobId={trimJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
              )}
              {trimMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{trimMessage}</p>}
            </div>

            {/* Combine clips — join the picked clips into one video. */}
            <div>
              <h3 className="text-base font-semibold">Combine clips into one video</h3>
              <p className="mt-1 text-sm text-gray-400">Tick the boxes on the clips above (at least 2), give the combined video a name, and join them in list order — one MP4 with one subtitle file. Your clips stay exactly as they are.</p>
              <div className="mt-3 flex flex-col gap-3 sm:flex-row">
                <div className="flex-1">
                  <label className="label" htmlFor="combine-title">Combined video title (optional)</label>
                  <input id="combine-title" type="text" className="input" placeholder="e.g. Best moments" value={combineTitle} onChange={(e) => setCombineTitle(e.target.value)} />
                </div>
                <button className="btn-primary justify-center sm:self-end" onClick={startCombine} disabled={busy || combineSelected.length < 2}>Combine {combineSelected.length} selected clip{combineSelected.length === 1 ? '' : 's'}</button>
              </div>
              {combineJob && combineJob.status !== 'done' && combineJob.status !== 'failed' && (
                <div className="mt-4"><LiveProgress jobId={combineJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
              )}
              {combineMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{combineMessage}</p>}
            </div>

            {/* Combined videos — watch and download what the combiner made. */}
            {combined.length > 0 && (
              <div>
                <h3 className="text-base font-semibold">Combined videos</h3>
                <div className="mt-3 space-y-3">
                  {combined.map((v) => (
                    <div key={v.id} className="rounded-lg border border-white/10 p-3">
                      <div className="flex flex-col gap-3 sm:flex-row">
                        <video key={v.id} src={combinedUrls[v.id]} controls preload="metadata" className="h-44 w-28 shrink-0 rounded-lg bg-black object-cover" />
                        <div className="min-w-0 flex-1">
                          <p className="font-medium">{v.title}</p>
                          <p className="mt-1 text-sm text-gray-400">{v.duration_sec}s · {v.width}×{v.height} · {(v.size_bytes / 1024).toFixed(0)} KB · {v.clip_titles.join(' + ')}</p>
                          <div className="mt-3 flex flex-wrap gap-3">
                            <button className="btn-ghost" onClick={() => downloadFile(v.video_url, safeName(v.title, 'mp4'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download MP4'}</button>
                            <button className="btn-ghost" onClick={() => downloadFile(v.srt_url, safeName(v.title, 'srt'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download SRT'}</button>
                          </div>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Download centre — everything, or one clip at a time. */}
            <div>
              <h3 className="text-base font-semibold">Download centre</h3>
              <div className="mt-3 flex flex-wrap gap-3">
                <button className="btn-primary" onClick={() => downloadFile(`/api/projects/${project.id}/download-all`, 'shortsage-clips.zip')} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download all clips (ZIP)'}</button>
              </div>
              <p className="mt-2 text-xs text-gray-500">The ZIP holds every rendered clip (MP4 + SRT each), in the order above. Or download one clip:</p>
              <p className="mt-2 text-xs text-gray-500">Publishing uploads only the clip you choose, to the account you connected, when you press the button — ShortSage never posts anything on your behalf without that press. YouTube uploads are private by default; TikTok uploads are Only me by default.</p>
              {publishMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{publishMessage}</p>}
              <div className="mt-3 space-y-2">
                {clips.map((c) => (
                  <div key={c.id} className="rounded-lg border border-white/10 px-3 py-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm">{c.title} · {(c.size_bytes / 1024).toFixed(0)} KB</span>
                      <span className="flex gap-3">
                        <button className="btn-ghost" onClick={() => downloadFile(c.video_url, safeName(c.title, 'mp4'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download MP4'}</button>
                        <button className="btn-ghost" onClick={() => downloadFile(c.srt_url, safeName(c.title, 'srt'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download SRT'}</button>
                        <button className="btn-ghost" onClick={() => publishClip(c)} disabled={publishingId === c.id || busy}>{publishingId === c.id ? 'Publishing…' : 'Publish to YouTube'}</button>
                        <button className="btn-ghost" onClick={() => openPublishForm(c, 'instagram')} disabled={publishingId === c.id || busy}>Publish to Instagram</button>
                        <button className="btn-ghost" onClick={() => openPublishForm(c, 'facebook')} disabled={publishingId === c.id || busy}>Publish to Facebook</button>
                        <button className="btn-ghost" onClick={() => openPublishForm(c, 'tiktok')} disabled={publishingId === c.id || busy}>Publish to TikTok</button>
                      </span>
                    </div>
                    {publishForm && publishForm.clipId === c.id && (
                      <div className="mt-3 space-y-2 rounded-lg border border-white/10 bg-white/5 p-3">
                        {publishForm.platform === 'instagram' ? (
                          <>
                            <label className="block text-xs text-gray-400">Instagram account
                              <select aria-label="Instagram account" className="mt-1 w-full rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-sm text-white" value={igAccountId} onChange={(e) => setIgAccountId(e.target.value)}>
                                {igAccounts.map((a) => (
                                  <option key={a.user_fbid} value={a.user_fbid}>@{a.username}</option>
                                ))}
                              </select>
                            </label>
                            <label className="block text-xs text-gray-400">Reel caption
                              <input aria-label="Instagram reel caption" className="mt-1 w-full rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-sm text-white" value={igCaption} maxLength={2200} onChange={(e) => setIgCaption(e.target.value)} />
                            </label>
                          </>
                        ) : publishForm.platform === 'tiktok' ? (
                          <>
                            <label className="block text-xs text-gray-400">Who can see it on TikTok
                              <select aria-label="TikTok privacy" className="mt-1 w-full rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-sm text-white" value={ttPrivacy} onChange={(e) => setTtPrivacy(e.target.value)} disabled={!ttConnected}>
                                <option value="SELF_ONLY">Only me</option>
                                <option value="PUBLIC_TO_EVERYONE">Everyone</option>
                                <option value="MUTUAL_FOLLOW_FRIENDS">Mutual follow friends</option>
                                <option value="FOLLOWER_OF_CREATOR">Followers</option>
                              </select>
                            </label>
                            <label className="block text-xs text-gray-400">Video title
                              <input aria-label="TikTok video title" className="mt-1 w-full rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-sm text-white" value={ttTitle} maxLength={2200} onChange={(e) => setTtTitle(e.target.value)} disabled={!ttConnected} />
                            </label>
                            {!ttClientConfigured && <p className="text-xs text-amber-300">TikTok is not set up yet — the admin needs to add the TikTok client key + secret in the admin panel first.</p>}
                            {ttClientConfigured && !ttConnected && <p className="text-xs text-amber-300">No TikTok account is connected — connect the TikTok account in the admin panel first.</p>}
                          </>
                        ) : (
                          <>
                            <label className="block text-xs text-gray-400">Post to
                              <select aria-label="Facebook destination" className="mt-1 w-full rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-sm text-white" value={fbDestination} onChange={(e) => setFbDestination(e.target.value)} disabled={!fbConnected}>
                                <option value="personal">My personal profile</option>
                                {fbPages.map((p) => (
                                  <option key={p.id} value={p.id}>Page: {p.name}</option>
                                ))}
                              </select>
                            </label>
                            <label className="block text-xs text-gray-400">Reel caption
                              <input aria-label="Facebook reel caption" className="mt-1 w-full rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-sm text-white" value={fbCaption} maxLength={1024} onChange={(e) => setFbCaption(e.target.value)} />
                            </label>
                          </>
                        )}
                        <div className="flex gap-3">
                          <button className="btn-primary" onClick={() => submitPublishForm(c)} disabled={publishingId === c.id || busy}>{publishingId === c.id ? 'Posting…' : publishForm.platform === 'tiktok' ? 'Post to TikTok' : `Post Reel to ${publishForm.platform === 'instagram' ? 'Instagram' : 'Facebook'}`}</button>
                          <button className="btn-ghost" onClick={() => setPublishForm(null)}>Cancel</button>
                        </div>
                        {publishForm.platform === 'tiktok' ? (
                          <p className="text-xs text-gray-500">By pressing Post, you agree that ShortSage will upload only this clip to the connected TikTok account, using the connection you granted. We never post anything else. Only me means only you can see it on TikTok. Note: until TikTok approves (audits) the ShortSage app, TikTok keeps API posts visible only to the account owner, even if you pick Everyone.</p>
                        ) : (
                          <p className="text-xs text-gray-500">By pressing Post, you agree that ShortSage will upload only this clip to the {publishForm.platform === 'instagram' ? 'Instagram' : 'Facebook'} account above, using the connection you granted. We never post anything else. Posting is public — the Reel goes live as soon as you press Post.</p>
                        )}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>

      <div className="card mt-4 p-6">
        <h2 className="text-lg font-semibold">Delete this project</h2>
        <p className="mt-2 text-sm text-gray-400">You can delete anytime. Deleting removes the source video, generated clips and transcripts immediately. This cannot be undone.</p>
        {!confirmDelete ? (
          <button className="btn-ghost mt-4 !border-red-500/50 !text-red-300" onClick={() => setConfirmDelete(true)} disabled={busy}>Delete project…</button>
        ) : (
          <div className="mt-4 flex gap-3">
            <button className="rounded-xl bg-red-600 px-4 py-2 text-sm font-semibold text-white" onClick={remove} disabled={busy}>{busy ? 'Deleting…' : 'Yes, delete it'}</button>
            <button className="btn-ghost" onClick={() => setConfirmDelete(false)}>Cancel</button>
          </div>
        )}
      </div>
    </div>
  );
}

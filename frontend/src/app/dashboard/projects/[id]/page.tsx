'use client';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import CaptionLanguageSelector from '@/components/CaptionLanguageSelector';
import CaptionFontStatus from '@/components/CaptionFontStatus';
import CaptionFontPicker, { captionPreviewFontFamily } from '@/components/CaptionFontPicker';
import LiveProgress from '@/components/LiveProgress';
import RatioPicker from '@/components/RatioPicker';
import ReframeEditor from '@/components/ReframeEditor';
import TranslationEditor from '@/components/TranslationEditor';
import BrollEditor from '@/components/BrollEditor';
import MediaLibraryBox from '@/components/MediaLibraryBox';
import BrandKitClipApply from '@/components/BrandKitClipApply';
import type { ResolvedTemplate } from '@/lib/brandkit';
import { analyzeProject, acceptAutoEdit, acceptProjectEnhance, cancelPublishJob, cleanClip, combineClips, createDemoJob, deleteProject, discardAutoEdit, discardProjectEnhance, downloadWithAuth, fetchAnalysis, fetchAutoEdit, fetchCaptionLanguages, fetchCaptionLines, fetchClipPublishJobs, fetchClips, fetchCombined, fetchConnections, fetchMediaBlob, fetchProject, fetchProjectBootstrap, fetchProjectEnhance, fetchProWait, checkProWaitNow, useLiteNow, cancelProWait, fetchPublishJob, fetchTikTokCreatorInfo, fetchWorkspaceSummary, listWorkspaceConnections, metaPages, previewAutoEdit, previewClipClean, previewClipEnhance, enhanceClip, undoClipEnhance, previewProjectEnhance, startProjectEnhance, publishClip, publishClipToYoutube, renderProject, reorderClips, restyleClip, retentionLabel, expiryCountdown, retryPublishJob, saveCaptionLines, saveClipCaption, searchMoments, scheduleClip, setClipDuration, setClipRatio, startAutoEdit, trimClip, undoClipClean, updateHighlights, updateProjectName, updateProjectRetention, workspaceTiktokCreatorInfo, adminMe, applyRecipe, ApiError, type AutoEditPreview, type AutoEditRecord, type CaptionLanguageFont, type CaptionLine, type CaptionStyle, type CleanPreview, type CombinedVideo, type EnhancePreview, type EnhanceRecord, type FeatureFlags, type HighlightClip, type JobProgress, type MomentMatch, type MomentSearchResult, type Plan, type ProWaitState, type Project, type ProjectAnalysis, type PublishJob, type Recipe, type RenderedClip, type TikTokCreatorInfo, type TranscriptionQuality, type TranscriptionQualityState } from '@/lib/api';
import { isSafetyLimitCode, parseLimitDetail, type LimitDetail } from '@/lib/limits';
import { LITE_UPGRADE_NOTICE_BODY, LITE_UPGRADE_NOTICE_CTA, LITE_UPGRADE_NOTICE_HREF, LITE_UPGRADE_NOTICE_TITLE, shouldShowLiteUpgradeNotice } from '@/lib/lite-notice';
import LimitErrorNotice from '@/components/LimitErrorNotice';

// Plain-word labels for the clip movement (animation) choices.
const CLIP_ANIMATION_LABELS: Record<string, string> = {
  none: 'Off',
  zoom_in: 'Slow zoom in',
  zoom_out: 'Slow zoom out',
  pan_left: 'Pan left',
  pan_right: 'Pan right',
  punch_in: 'Punch in at the start',
};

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
  const [animation, setAnimation] = useState('none');
  const [newName, setNewName] = useState('');
  const [renameMessage, setRenameMessage] = useState('');
  const [analysis, setAnalysis] = useState<ProjectAnalysis | null>(null);
  const [analysisJob, setAnalysisJob] = useState<JobProgress | null>(null);
  const [analysisMessage, setAnalysisMessage] = useState('');
  // Language picker for the low-confidence guard: when analysis
  // needs_language_choice, the user picks the real language here and
  // re-analyses with it (detection bypassed).
  const [langChoice, setLangChoice] = useState('en');
  const [clipMax, setClipMax] = useState(60);
  const [clipMaxMessage, setClipMaxMessage] = useState('');
  // Recipes — one-tap presets (docs/recipes-spec.md).
  const [recipes, setRecipes] = useState<Recipe[]>([]);
  const [recipeMessage, setRecipeMessage] = useState('');
  const [selectedIdx, setSelectedIdx] = useState<number[]>([]);
  const [highlightSort, setHighlightSort] = useState<'score' | 'time'>('score');
  const [showTranscript, setShowTranscript] = useState(false);
  const [customStart, setCustomStart] = useState('');
  const [customEnd, setCustomEnd] = useState('');
  const [customTitle, setCustomTitle] = useState('');
  // Prompt-to-clip ("Find a moment..."): plain-words search over
  // the transcript. Results are highlight-shaped; "Make a clip"
  // adds one to the clip list exactly like "Add my own clip".
  const [momentQuery, setMomentQuery] = useState('');
  const [momentResult, setMomentResult] = useState<MomentSearchResult | null>(null);
  const [momentBusy, setMomentBusy] = useState(false);
  const [momentError, setMomentError] = useState('');
  const [renderJob, setRenderJob] = useState<JobProgress | null>(null);
  const [renderMessage, setRenderMessage] = useState('');
  const [renderLimit, setRenderLimit] = useState<LimitDetail | null>(null);
  const [analysisLimit, setAnalysisLimit] = useState<LimitDetail | null>(null);
  // Transcription quality picker ("ShortSage Lite" / "ShortSage
  // Pro"): the choice travels with the analyze request and the
  // server enforces it. State comes from /api/transcription-quality
  // (server-resolved default + whether Pro is locked for a free
  // account whose one Pro trial video is spent).
  const [qualityState, setQualityState] = useState<TranscriptionQualityState | null>(null);
  const [quality, setQuality] = useState<TranscriptionQuality | null>(null);
  const [qualityUpgrade, setQualityUpgrade] = useState(false);
  // Lite upgrade notice: shown only when a FREE user explicitly
  // picks ShortSage Lite (never on page load from a default, never
  // to paid users — they chose Lite deliberately). Non-blocking
  // and dismissible: Lite stays selected and usable either way.
  const [litePicked, setLitePicked] = useState(false);
  const [liteNoticeDismissed, setLiteNoticeDismissed] = useState(false);
  const [clips, setClips] = useState<RenderedClip[]>([]);
  const [previewIdx, setPreviewIdx] = useState(0);
  const [trimJob, setTrimJob] = useState<JobProgress | null>(null);
  const [trimMessage, setTrimMessage] = useState('');
  const [trimLimit, setTrimLimit] = useState<LimitDetail | null>(null);
  const [trimStart, setTrimStart] = useState('');
  const [trimEnd, setTrimEnd] = useState('');
  // Virality score + word-highlight captions (server flags gate both).
  const [flags, setFlags] = useState<FeatureFlags | null>(null);
  const [captionStyle, setCaptionStyle] = useState<CaptionStyle | null>(null);
  const [captionLines, setCaptionLines] = useState<CaptionLine[]>([]);
  const [captionMode, setCaptionMode] = useState('');
  const [captionFallback, setCaptionFallback] = useState('');
  const [captionEditorOpen, setCaptionEditorOpen] = useState(false);
  const [captionLinesMessage, setCaptionLinesMessage] = useState('');
  // Caption font picker — there is NO per-clip font slot: the renderer
  // always uses the caption language's font. Admins pick the language
  // default here (it applies on the next re-render); everyone else gets
  // a preview only, and the picker says so. `previewFont` is applied
  // to the live style preview below so a pick visibly changes it.
  const [isAdmin, setIsAdmin] = useState(false);
  const [captionLangFontFile, setCaptionLangFontFile] = useState<string | null>(null);
  const [previewFont, setPreviewFont] = useState<CaptionLanguageFont | null>(null);
  const [restyleJob, setRestyleJob] = useState<JobProgress | null>(null);
  const [restyleMessage, setRestyleMessage] = useState('');
  const [restyleLimit, setRestyleLimit] = useState<LimitDetail | null>(null);
  const [combined, setCombined] = useState<CombinedVideo[]>([]);
  const [combineJob, setCombineJob] = useState<JobProgress | null>(null);
  const [combineMessage, setCombineMessage] = useState('');
  const [combineTitle, setCombineTitle] = useState('');
  const [combineTransition, setCombineTransition] = useState('cut');
  const [combineSelected, setCombineSelected] = useState<string[]>([]);
  const [publishMessage, setPublishMessage] = useState('');
  const [publishingId, setPublishingId] = useState<string | null>(null);
  const [publishForm, setPublishForm] = useState<{ clipId: string; platform: 'instagram' | 'facebook' | 'tiktok' | 'youtube' } | null>(null);
  // Phase 2: filler/silence clean-up + YouTube auto-post (server flags gate both).
  const [cleanSilence, setCleanSilence] = useState(true);
  const [cleanFillers, setCleanFillers] = useState(true);
  const [cleanStrength, setCleanStrength] = useState('normal');
  const [cleanPreview, setCleanPreview] = useState<CleanPreview | null>(null);
  const [cleanJob, setCleanJob] = useState<JobProgress | null>(null);
  const [cleanMessage, setCleanMessage] = useState('');
  const [cleanLimit, setCleanLimit] = useState<LimitDetail | null>(null);
  // Auto-edit — one-click clean-up of the whole video (silences +
  // filler words). The edited version is a NEW file; the original
  // is never touched. It never re-transcribes and never charges
  // minutes. The record is a preview until the user accepts it.
  const [autoSilence, setAutoSilence] = useState(true);
  const [autoFillers, setAutoFillers] = useState(true);
  const [autoStrength, setAutoStrength] = useState('normal');
  const [autoPreview, setAutoPreview] = useState<AutoEditPreview | null>(null);
  const [autoJob, setAutoJob] = useState<JobProgress | null>(null);
  const [autoEdit, setAutoEdit] = useState<AutoEditRecord | null>(null);
  const [autoEditUrl, setAutoEditUrl] = useState('');
  const [autoEditLoaded, setAutoEditLoaded] = useState(false);
  const [autoMessage, setAutoMessage] = useState('');
  const [autoLimit, setAutoLimit] = useState<LimitDetail | null>(null);
  // Speech enhancement — clearer speech for one clip and for the
  // whole video (background noise down, loudness evened out). The
  // enhanced clip is a NEW clip (like a clean); the enhanced version
  // of the whole video is a preview until the user keeps it.
  const [enhancePreview, setEnhancePreview] = useState<EnhancePreview | null>(null);
  const [enhanceJob, setEnhanceJob] = useState<JobProgress | null>(null);
  const [enhanceMessage, setEnhanceMessage] = useState('');
  const [enhanceLimit, setEnhanceLimit] = useState<LimitDetail | null>(null);
  const [projectEnhancePreview, setProjectEnhancePreview] = useState<EnhancePreview | null>(null);
  const [projectEnhanceJob, setProjectEnhanceJob] = useState<JobProgress | null>(null);
  const [projectEnhance, setProjectEnhance] = useState<EnhanceRecord | null>(null);
  const [projectEnhanceUrl, setProjectEnhanceUrl] = useState('');
  const [projectEnhanceLoaded, setProjectEnhanceLoaded] = useState(false);
  const [projectEnhanceMessage, setProjectEnhanceMessage] = useState('');
  const [projectEnhanceLimit, setProjectEnhanceLimit] = useState<LimitDetail | null>(null);
  // The applied recipe is DERIVED, never stored in state: it is
  // the recipe whose settings exactly match the current clip length
  // + clean-up toggles, so the picker never shows a recipe as
  // active after the user changed a setting by hand.
  const appliedRecipe = recipes.find((r) =>
    r.settings.max_clip_sec === clipMax
    && r.settings.remove_silence === cleanSilence
    && r.settings.remove_fillers === cleanFillers
    && r.settings.strength === cleanStrength
  ) ?? null;
  const [ytTitle, setYtTitle] = useState('');
  const [ytDescription, setYtDescription] = useState('');
  const [ytTags, setYtTags] = useState('');
  const [ytPrivacy, setYtPrivacy] = useState('private');
  const [ytAccount, setYtAccount] = useState('');
  const [ytAuditStatus, setYtAuditStatus] = useState('pending');
  const [ytPlanOk, setYtPlanOk] = useState<boolean | null>(null);
  const [ytJobs, setYtJobs] = useState<PublishJob[]>([]);
  const [ytJob, setYtJob] = useState<PublishJob | null>(null);
  const [fbPages, setFbPages] = useState<{ id: string; name: string }[]>([]);
  const [fbConnected, setFbConnected] = useState(false);
  const [fbCaption, setFbCaption] = useState('');
  const [ttTitle, setTtTitle] = useState('');
  const [ttPrivacy, setTtPrivacy] = useState('SELF_ONLY');
  const [ttConnected, setTtConnected] = useState(false);
  // Phase 3: per-user job-based publishing (Instagram / Facebook /
  // TikTok) + scheduler. pubJob is the current job for the open
  // platform form (YouTube keeps its own ytJob flow).
  const [pubJob, setPubJob] = useState<PublishJob | null>(null);
  const [pubJobs, setPubJobs] = useState<PublishJob[]>([]);
  const [igConnName, setIgConnName] = useState('');
  const [igReviewStatus, setIgReviewStatus] = useState('pending');
  const [fbPageId, setFbPageId] = useState('');
  const [fbReviewStatus, setFbReviewStatus] = useState('pending');
  const [ttCreator, setTtCreator] = useState<TikTokCreatorInfo | null>(null);
  const [ttAuditStatus, setTtAuditStatus] = useState('pending');
  const [ttCommercial, setTtCommercial] = useState(false);
  const [ttMusicConsent, setTtMusicConsent] = useState(true);
  const [ttIsAigc, setTtIsAigc] = useState(false);
  const [pubCaption, setPubCaption] = useState('');
  const [pubTags, setPubTags] = useState('');
  // Scheduler: "now" posts immediately; "schedule" queues the job
  // for the date/time in the user's timezone.
  const [schedMode, setSchedMode] = useState<'now' | 'schedule'>('now');
  const [schedDateTime, setSchedDateTime] = useState('');
  const [schedTimezone, setSchedTimezone] = useState(
    () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch { return 'UTC'; } },
  );
  const [schedPlanOk, setSchedPlanOk] = useState<boolean | null>(null);
  const [schedMax, setSchedMax] = useState<number | null>(null);
  const [schedCount, setSchedCount] = useState(0);
  // Media is gated like everything else, and <video>/<a> cannot send an
  // Authorization header — so previews and downloads load through the
  // session token as blob URLs (fetchMediaBlob / downloadWithAuth).
  const [previewUrl, setPreviewUrl] = useState('');
  const [previewLoading, setPreviewLoading] = useState(false);
  const [combinedUrls, setCombinedUrls] = useState<Record<string, string>>({});
  const [thumbUrls, setThumbUrls] = useState<Record<string, string>>({});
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

  // Thumbnails: one small still per clip and combined video, loaded
  // once as blob URLs (same auth pattern as the video previews).
  // A missing thumbnail_url on an old record falls back to the
  // derivable endpoint path.
  useEffect(() => {
    let alive = true;
    const load = (id: string, url: string | undefined, fallback: string) => {
      if (thumbUrls[id]) return;
      fetchMediaBlob(url || fallback)
        .then((blobUrl) => { if (alive) setThumbUrls((m) => ({ ...m, [id]: blobUrl })); })
        .catch(() => {});
    };
    clips.forEach((c) => load(c.id, c.thumbnail_url, `/api/clips/${c.id}/thumbnail`));
    combined.forEach((v) => load(v.id, v.thumbnail_url, `/api/combined/${v.id}/thumbnail`));
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clips, combined]);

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

  // Recipes — apply a one-tap preset: the server stores the
  // recipe's clip length + clean-up defaults, and the page updates
  // every box that shows those settings, so what you see is what
  // the next analysis and render will use.
  async function applyRecipeChoice(slug: string) {
    if (!project) return;
    setBusy(true); setRecipeMessage('');
    try {
      const res = await applyRecipe(project.id, slug);
      setClipMax(res.settings.max_clip_sec);
      setCleanSilence(res.settings.remove_silence);
      setCleanFillers(res.settings.remove_fillers);
      setCleanStrength(res.settings.strength);
      setAutoSilence(res.settings.remove_silence);
      setAutoFillers(res.settings.remove_fillers);
      setAutoStrength(res.settings.strength);
      setRecipeMessage(res.message);
    } catch (e) { setRecipeMessage(e instanceof Error ? e.message : 'Could not apply this recipe.'); }
    setBusy(false);
  }

  async function startAnalysis(language?: string) {
    if (!project) return;
    setBusy(true); setAnalysisMessage(''); setAnalysisLimit(null); setQualityUpgrade(false);
    try {
      const res = await analyzeProject(project.id, language, quality ?? undefined);
      setAnalysisJob(res.job);
      setAnalysisMessage(language
        ? `Analysis queued — transcribing in ${language} (detection bypassed).`
        : 'Analysis queued — transcription is running.');
    } catch (e) {
      // 402 = free account, Pro picked, trial video already spent.
      // The server refuses before queueing; show the upgrade prompt
      // instead of a generic error.
      if (e instanceof ApiError && e.status === 402) {
        setQualityUpgrade(true);
        setAnalysisMessage(e.message);
      } else {
        const limit = parseLimitDetail(e);
        if (limit && limit.code) { setAnalysisLimit(limit); setAnalysisMessage(''); }
        else setAnalysisMessage(e instanceof Error ? e.message : 'Could not start analysis.');
      }
    }
    setBusy(false);
  }

  // Transcription quality picker ("ShortSage Lite" / "ShortSage
  // Pro" by default). Pro is locked for free accounts whose one Pro
  // trial video is spent — clicking it shows "Upgrade to use this"
  // instead of starting analysis. Copy sells the difference
  // honestly (accuracy / speed — all plans include all languages)
  // without naming any provider or model. Display names come from
  // the server
  // (/api/transcription-quality) — an admin rename renames the
  // picker everywhere; the hardcoded names here are only the
  // fallback before that endpoint answers.
  const [proWait, setProWait] = useState<ProWaitState | null>(null);
  const [proWaitBusy, setProWaitBusy] = useState(false);
  const [proWaitMessage, setProWaitMessage] = useState('');

  // Pro wait (user decision 2026-11-26): when ShortSage Pro is
  // unavailable, a Pro analysis pauses instead of silently falling
  // back to Lite. The box shows the server's plain-words reason and
  // the choice: keep waiting (the job starts automatically when Pro
  // is back — no maximum wait), check now, use Lite now (with the
  // accuracy note), or cancel the wait.
  function proWaitBox() {
    if (!proWait || proWait.status !== 'waiting') return null;
    const pid = project?.id;
    if (!pid) return null;
    const waitingMins = Math.max(0, Math.floor((proWait.waited_seconds ?? 0) / 60));
    const waited = waitingMins < 1 ? 'just now' : waitingMins === 1 ? '1 minute' : `${waitingMins} minutes`;
    return (
      <div role="alert" aria-label="Waiting for ShortSage Pro" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4">
        <p className="text-sm font-medium">Waiting for ShortSage Pro</p>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">{proWait.message}</p>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">Waiting since {waited}. There is no time limit — it will start on its own when Pro is ready, or you can choose below.</p>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button type="button" className="btn-brand" disabled={proWaitBusy} onClick={async () => {
            setProWaitBusy(true); setProWaitMessage('');
            try {
              const r = await checkProWaitNow(pid);
              if (r.available && r.job) { setAnalysisJob(r.job); setProWait(null); setAnalysisMessage('ShortSage Pro is back — analysis is running.'); }
              else if (r.throttled) setProWaitMessage('Checked just now — still waiting. Try again in a few seconds.');
              else { setProWaitMessage('Still waiting for ShortSage Pro.'); if (r.wait) setProWait(r.wait); }
            } catch (e) { setProWaitMessage(e instanceof Error ? e.message : 'Could not check right now.'); }
            setProWaitBusy(false);
          }}>{proWaitBusy ? 'Checking…' : 'Check now'}</button>
          <button type="button" className="rounded-lg border border-[var(--ss-line)] px-3 py-2 text-sm" disabled={proWaitBusy} onClick={async () => {
            setProWaitBusy(true); setProWaitMessage('');
            try {
              const r = await useLiteNow(pid);
              if (r.job) setAnalysisJob(r.job);
              setProWait(null);
              // The sweeper may have resumed the job with Pro a
              // moment earlier — then Lite is pointless and the job
              // is already running with Pro.
              setAnalysisMessage(r.wait.status === 'resumed'
                ? 'ShortSage Pro is back — analysis is running.'
                : 'Running with ShortSage Lite now — the script may not be fully accurate.');
            } catch (e) { setProWaitMessage(e instanceof Error ? e.message : 'Could not start with Lite.'); }
            setProWaitBusy(false);
          }}>Use ShortSage Lite now</button>
          <button type="button" className="text-sm text-[var(--ss-muted)] underline" disabled={proWaitBusy} onClick={async () => {
            setProWaitBusy(true); setProWaitMessage('');
            try {
              await cancelProWait(pid);
              setProWait(null); setAnalysisJob(null);
              setAnalysisMessage('Waiting cancelled — analyse again whenever you are ready.');
            } catch (e) { setProWaitMessage(e instanceof Error ? e.message : 'Could not cancel the wait.'); }
            setProWaitBusy(false);
          }}>Cancel waiting</button>
        </div>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">{proWait.lite_note}</p>
        {proWaitMessage && <p role="status" className="mt-2 text-sm text-[var(--ss-muted)]">{proWaitMessage}</p>}
      </div>
    );
  }
  function qualityPicker() {
    const locked = qualityState?.pro_locked ?? false;
    const isFree = (qualityState?.plan_slug ?? 'starter') === 'starter';
    const picked = quality ?? qualityState?.default_quality ?? 'standard';
    const liteName = qualityState?.names.standard ?? 'ShortSage Lite';
    const proName = qualityState?.names.pro ?? 'ShortSage Pro';
    const card = (q: TranscriptionQuality, title: string, desc: string, badge: string | null, onPick: () => void) => (
      <button type="button" onClick={onPick} disabled={busy}
        className={`rounded-lg border p-4 text-left ${picked === q ? 'border-[var(--ss-accent)] bg-brand-soft' : 'border-[var(--ss-line)] hover:border-[var(--ss-accent)]'}`}>
        <span className="flex items-center justify-between gap-2">
          <span className="font-semibold">{title}</span>
          {badge && <span className="rounded-full border border-[var(--ss-line)] px-2 py-0.5 text-xs text-[var(--ss-muted)]">{badge}</span>}
        </span>
        <span className="mt-1 block text-sm text-[var(--ss-muted)]">{desc}</span>
      </button>
    );
    const proBadge = locked ? 'Locked'
      : picked === 'pro' ? 'Selected'
      : isFree && qualityState && !qualityState.taste_used ? 'One free trial video' : null;
    const showLiteNotice = shouldShowLiteUpgradeNotice({
      planSlug: qualityState?.plan_slug, pickedQuality: picked,
      litePicked, dismissed: liteNoticeDismissed,
    });
    return (
      <div className="mt-4">
        <p className="text-sm font-medium">Transcription quality</p>
        <div className="mt-2 grid gap-3 sm:grid-cols-2">
          {card('standard', liteName, 'Free, included in your minutes. Clear transcripts for everyday videos.', picked === 'standard' ? 'Selected' : null, () => { setQuality('standard'); setQualityUpgrade(false); setLitePicked(true); setLiteNoticeDismissed(false); })}
          {card('pro', proName, 'Premium quality. More accurate scripts, including regional languages, faster results.', proBadge, () => {
            if (locked) { setQualityUpgrade(true); return; }
            setQuality('pro'); setQualityUpgrade(false); setLitePicked(false);
          })}
        </div>
        {showLiteNotice && (
          <div role="note" aria-label="ShortSage Pro upgrade notice" className="mt-3 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-4">
            <p className="text-sm font-medium">{LITE_UPGRADE_NOTICE_TITLE}</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">{LITE_UPGRADE_NOTICE_BODY}</p>
            <div className="mt-3 flex flex-wrap items-center gap-3">
              <a href={LITE_UPGRADE_NOTICE_HREF} className="btn-brand inline-flex">{LITE_UPGRADE_NOTICE_CTA} →</a>
              <button type="button" onClick={() => setLiteNoticeDismissed(true)} className="text-sm text-[var(--ss-muted)] underline">Dismiss</button>
            </div>
          </div>
        )}
        {qualityUpgrade && (
          <div role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4">
            <p className="text-sm font-medium text-amber-300">Upgrade to use this</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">{proName} transcription is a premium feature. Free accounts can try it on one video — you have already used that trial.</p>
            <a href="/dashboard/upgrade" className="btn-brand mt-3 inline-flex">See plans and upgrade →</a>
          </div>
        )}
      </div>
    );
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
    // The server drops clips shorter than 3s when the selection is
    // saved (validate_highlights) — tell the user now instead of
    // silently losing the clip on save (glitch hunt 2026-11-27).
    if (end - start < 3) {
      setAnalysisMessage('Clips must be at least 3 seconds long — shorter clips are dropped when you save.');
      return;
    }
    const clip: HighlightClip = { start, end, title: customTitle.trim() || 'My clip' };
    setAnalysis({ ...analysis, highlights: [...analysis.highlights, clip], selected: [...analysis.selected, clip] });
    setSelectedIdx([...selectedIdx, analysis.highlights.length]);
    setCustomStart(''); setCustomEnd(''); setCustomTitle('');
  }

  async function runMomentSearch() {
    if (!project || !analysis) return;
    const q = momentQuery.trim();
    if (!q) { setMomentError('Type a moment or topic to search for.'); return; }
    setMomentBusy(true); setMomentError(''); setMomentResult(null);
    try {
      const r = await searchMoments(project.id, q);
      setMomentResult(r);
    } catch (e) { setMomentError(e instanceof Error ? e.message : 'Could not search this video.'); }
    setMomentBusy(false);
  }

  function addMomentClip(match: MomentMatch) {
    if (!analysis) return;
    const clip: HighlightClip = { start: match.start, end: match.end, title: match.title, reason: match.reason };
    const already = analysis.highlights.some((c) => Math.abs(c.start - clip.start) < 0.5 && Math.abs(c.end - clip.end) < 0.5);
    if (already) { setAnalysisMessage('That moment is already in your clips.'); return; }
    setAnalysis({ ...analysis, highlights: [...analysis.highlights, clip], selected: [...analysis.selected, clip] });
    setSelectedIdx([...selectedIdx, analysis.highlights.length]);
    setAnalysisMessage('Added — save the selection to keep it, then render.');
  }

  // Poll the analysis job until it finishes, then load the result.
  // 4-second ticks (rate-limit self-429 fix, 2026-11-26): at 2 s one
  // active job alone cost 30 requests/min — half the Free 60/min
  // general budget — so a page load plus an active job tripped the
  // app's own limit. LiveProgress still shows SSE-driven updates
  // instantly when the stream is up; these ticks only detect the
  // terminal state and fetch the result, where 4 s is unnoticeable.
  useEffect(() => {
    if (!analysisJob || analysisJob.status === 'done' || analysisJob.status === 'failed' || analysisJob.status === 'cancelled') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(analysisJob.id);
        setAnalysisJob(j);
        if (j.status === 'waiting_for_pro') {
          // The job is paused, not transcribing — drop the
          // "transcription is running" message; the wait box is the status now.
          setAnalysisMessage('');
          // Pro wait: load the full wait record (plain-words reason
          // + Lite note) once, so the choice box can render.
          try { const w = await fetchProWait(id); setProWait(w); } catch { /* record loads on the next tick */ }
        } else if (j.status === 'done') {
          const a = await fetchAnalysis(id);
          setAnalysis(a);
          setSelectedIdx(a.highlights.map((_, i) => i));
          setAnalysisMessage(a.highlights.length > 0
            ? `Analysis complete — ${a.highlights.length} highlights found.`
            : 'Transcript is ready. AI highlights are not set up yet — pick your own clips below.');
        } else if (j.status === 'failed') {
          setAnalysisMessage(j.error ? `Analysis failed: ${j.error}` : 'Analysis failed.');
          // A low-confidence detection still saves a flagged analysis
          // (needs_language_choice) — load it so the language picker
          // below shows without a page reload.
          try {
            const a = await fetchAnalysis(id);
            setAnalysis(a);
            if (a.needs_language_choice) setLangChoice(a.language && a.language !== 'unknown' ? a.language : 'en');
          } catch { /* no analysis saved — nothing to show */ }
        }
      } catch { /* keep polling until the next tick */ }
    }, 4000);
    return () => clearInterval(t);
  }, [analysisJob, id]);

  async function startRender() {
    if (!project || !analysis) return;
    setBusy(true); setRenderMessage(''); setRenderLimit(null);
    try {
      const res = await renderProject(project.id, { ratio_id: ratio, caption_code: captionLang, animation });
      setRenderJob(res.job);
      setRenderMessage(`Render queued — ${res.clips.length} clip${res.clips.length === 1 ? '' : 's'} in ${ratio}, captions in ${captionLang}.${res.estimated_minutes != null ? ` Estimated cost: ${res.estimated_minutes} minutes${res.quality ? ` at ${res.quality.output_label}` : ''}.` : ''}`);
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setRenderLimit(limit); setRenderMessage(''); }
      else setRenderMessage(e instanceof Error ? e.message : 'Could not start the render.');
    }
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
    }, 4000);
    return () => clearInterval(t);
  }, [renderJob, id]);

  // Phase 5: preview player selection + trim + reorder.
  function selectPreview(i: number) {
    if (i < 0 || i >= clips.length) return;
    setPreviewIdx(i);
    setTrimStart(String(clips[i].start));
    setTrimEnd(String(clips[i].end));
    setTrimMessage('');
    setEnhancePreview(null);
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
    setBusy(true); setTrimMessage(''); setTrimLimit(null);
    try {
      const res = await trimClip(clip.id, { start, end });
      setTrimJob(res.job);
      setTrimMessage(`Trim queued — re-rendering '${clip.title}' from ${start}s to ${end}s.`);
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setTrimLimit(limit); setTrimMessage(''); }
      else setTrimMessage(e instanceof Error ? e.message : 'Could not start the trim.');
    }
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
    }, 4000);
    return () => clearInterval(t);
  }, [trimJob, id]);

  // Caption editor — edit text and timing, split and merge lines,
  // then re-render with the new style. A restyle re-renders only;
  // it never re-transcribes.
  const viralityOn = flags?.virality !== false;
  const wordCaptionsOn = flags?.word_captions !== false;

  // Emotion labels in plain words, from the audio-signal emotion
  // pass (backend/app/emotions.py). Unknown keys fall back to a
  // plain "Big moment" — the chip never shows a technical name.
  const EMOTION_LABELS: Record<string, string> = {
    applause: 'Applause',
    cheering: 'Cheering',
    laughter: 'Big laugh',
    crying: 'Crying',
    whispering: 'Whispering',
    shouting: 'Shouting',
    excitement: 'Exciting moment',
    joy: 'Happy',
    sadness: 'Sad moment',
    anger: 'Angry',
    fear: 'Scared moment',
    surprise: 'Surprising moment',
    disgust: 'Disgust',
    calm: 'Calm moment',
    confusion: 'Confusing moment',
    tension: 'Tense moment',
    pride: 'Proud moment',
    love: 'Loving moment',
    boredom: 'Boring moment',
    // Second scope update (2026-11-26): 15 new detectors.
    hungry: 'Hungry',
    pain: 'Pain',
    fighting: 'Fighting',
    tired: 'Tired',
    nervous: 'Nervous',
    embarrassed: 'Embarrassed',
    lonely: 'Lonely',
    hopeful: 'Hopeful',
    disappointed: 'Disappointed',
    frustrated: 'Frustrated',
    jealous: 'Jealous',
    guilty: 'Guilty',
    determined: 'Determined',
    grateful: 'Grateful',
    anxious: 'Anxious',
    // Third scope update (2026-11-26): 25 new detectors.
    amazed: 'Amazed',
    curious: 'Curious',
    confident: 'Confident',
    playful: 'Playful',
    serious: 'Serious',
    romantic: 'Romantic',
    inspired: 'Inspired',
    worried: 'Worried',
    stressed: 'Stressed',
    panicked: 'Panicked',
    brave: 'Brave',
    shy: 'Shy',
    friendly: 'Friendly',
    gentle: 'Gentle',
    energetic: 'Energetic',
    sleepy: 'Sleepy',
    heartbroken: 'Heartbroken',
    sorry: 'Sorry',
    pleading: 'Pleading',
    nostalgic: 'Nostalgic',
    helpless: 'Helpless',
    suspicious: 'Suspicious',
    annoyed: 'Annoyed',
    delighted: 'Delighted',
    content: 'Content',
    // Pattern: the feeling changing fast inside one segment.
    mood_swings: 'Mood swings',
  };

  function viralityBadgeClass(score: number) {
    if (score >= 70) return 'border-green-400/50 bg-green-500/15 text-green-200';
    if (score >= 40) return 'border-amber-400/50 bg-amber-500/15 text-amber-200';
    return 'border-[var(--ss-line)] bg-[var(--ss-raised)] text-[var(--ss-muted)]';
  }

  async function openCaptionEditor() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setCaptionEditorOpen(true);
    setCaptionLinesMessage('');
    try {
      const res = await fetchCaptionLines(clip.id);
      setCaptionLines(res.lines);
      setCaptionStyle(res.style);
      setCaptionMode(res.caption_mode);
      setCaptionFallback(res.caption_fallback);
    } catch (e) { setCaptionLinesMessage(e instanceof Error ? e.message : 'Could not load caption lines.'); }
  }

  function splitCaptionLine(i: number) {
    setCaptionLines((prev) => {
      const line = prev[i];
      if (!line) return prev;
      const words = line.text.split(/\s+/).filter(Boolean);
      if (words.length < 2 || line.end - line.start < 0.4) return prev;
      const mid = Math.round(((line.start + line.end) / 2) * 1000) / 1000;
      const half = Math.ceil(words.length / 2);
      const first: CaptionLine = { ...line, end: mid, text: words.slice(0, half).join(' '), words: (line.words || []).filter((w) => w.end <= mid) };
      const second: CaptionLine = { start: mid, end: line.end, text: words.slice(half).join(' '), words: (line.words || []).filter((w) => w.start >= mid) };
      const next = [...prev];
      next.splice(i, 1, first, second);
      return next;
    });
  }

  function mergeCaptionLine(i: number) {
    setCaptionLines((prev) => {
      if (i < 0 || i >= prev.length - 1) return prev;
      const merged: CaptionLine = {
        start: prev[i].start, end: prev[i + 1].end,
        text: `${prev[i].text} ${prev[i + 1].text}`.trim(),
        words: [...(prev[i].words || []), ...(prev[i + 1].words || [])],
      };
      const next = [...prev];
      next.splice(i, 2, merged);
      return next;
    });
  }

  async function saveCaptionEdits() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setBusy(true); setCaptionLinesMessage('');
    try {
      const saved = await saveCaptionLines(clip.id, captionLines);
      setCaptionLines(saved.lines);
      setCaptionLinesMessage('Caption edits saved — re-render below to burn them in.');
    } catch (e) { setCaptionLinesMessage(e instanceof Error ? e.message : 'Could not save caption edits.'); }
    setBusy(false);
  }

  async function startRestyle() {
    const clip = clips[previewIdx];
    if (!clip || !captionStyle) return;
    setBusy(true); setRestyleMessage(''); setRestyleLimit(null);
    try {
      await saveCaptionLines(clip.id, captionLines);
      const res = await restyleClip(clip.id, captionStyle);
      setRestyleJob(res.job);
      setRestyleMessage('Restyle queued — re-rendering this clip with the new caption style. The transcript is not re-run.');
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setRestyleLimit(limit); setRestyleMessage(''); }
      else setRestyleMessage(e instanceof Error ? e.message : 'Could not start the restyle.');
    }
    setBusy(false);
  }

  // Brand kit (Phase 6) — apply a saved template or preset to this
  // clip: it sets the caption style + colours in the caption editor
  // above. The user then presses "Save & re-render with this style".
  function applyBrandTemplate(resolved: ResolvedTemplate) {
    const s = resolved.caption_style as Record<string, unknown>;
    setCaptionStyle((prev) => {
      const base: CaptionStyle = prev ?? {
        max_words_per_line: 4, font_size: 72, text_color: '#FFFFFF',
        highlight_color: '#FFD60A', outline: 4, shadow: 2,
        background_box: false, position: 'bottom', animation: 'word_highlight',
      };
      return {
        ...base,
        max_words_per_line: typeof s.max_words_per_line === 'number' ? s.max_words_per_line : base.max_words_per_line,
        font_size: typeof s.font_size === 'number' ? s.font_size : base.font_size,
        text_color: typeof s.text_color === 'string' ? s.text_color : base.text_color,
        highlight_color: typeof s.highlight_color === 'string' ? s.highlight_color : base.highlight_color,
        outline: typeof s.outline === 'number' ? s.outline : base.outline,
        shadow: typeof s.shadow === 'number' ? s.shadow : base.shadow,
        background_box: typeof s.background_box === 'boolean' ? s.background_box : base.background_box,
        position: s.position === 'top' ? 'top' : 'bottom',
        animation: s.animation === 'none' ? 'none' : 'word_highlight',
      };
    });
  }

  // Poll the restyle job until it finishes, then reload the clips.
  useEffect(() => {
    if (!restyleJob || restyleJob.status === 'done' || restyleJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(restyleJob.id);
        setRestyleJob(j);
        if (j.status === 'done') {
          const c = await fetchClips(id);
          setClips(c);
          setRestyleMessage(j.message ?? 'Restyled.');
        } else if (j.status === 'failed') {
          setRestyleMessage(j.error ? `Restyle failed: ${j.error}` : 'Restyle failed — the original clip is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 4000);
    return () => clearInterval(t);
  }, [restyleJob, id]);

  // Phase 2 clean-up — remove silences and/or filler words from the
  // selected clip. Preview shows what would be removed first; Clean
  // renders a NEW clip and keeps the original so the user can undo.
  // A clean never re-transcribes and never charges minutes.
  const cleanOn = flags?.clip_cleaning !== false;
  const autoEditOn = flags?.auto_edit !== false;
  const enhanceOn = flags?.speech_enhancement !== false;
  const mediaLibraryOn = flags?.media_library !== false;
  const autoPostOn = flags?.youtube_autopost !== false;
  const canAutoPost = autoPostOn && (plan == null || plan.auto_post_enabled);
  // Phase 3: per-platform flags gate each publish button, and the
  // scheduler flag gates the schedule section.
  const igPostOn = flags?.instagram_autopost !== false;
  const fbPostOn = flags?.facebook_autopost !== false;
  const ttPostOn = flags?.tiktok_autopost !== false;
  const schedOn = flags?.scheduler !== false;
  const canIgPost = igPostOn && (plan == null || plan.auto_post_enabled);
  const canFbPost = fbPostOn && (plan == null || plan.auto_post_enabled);
  const canTtPost = ttPostOn && (plan == null || plan.auto_post_enabled);

  async function startCleanPreview() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setCleanMessage(''); setCleanLimit(null);
    try {
      const preview = await previewClipClean(clip.id, {
        remove_silence: cleanSilence, remove_fillers: cleanFillers, strength: cleanStrength,
      });
      setCleanPreview(preview);
    } catch (e) { setCleanMessage(e instanceof Error ? e.message : 'Could not preview the clean-up.'); }
  }

  async function startClean() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setBusy(true); setCleanMessage(''); setCleanLimit(null);
    try {
      const res = await cleanClip(clip.id, {
        remove_silence: cleanSilence, remove_fillers: cleanFillers, strength: cleanStrength,
      });
      setCleanJob(res.job);
      setCleanMessage('Clean-up queued — rendering the cleaned clip. The original stays untouched.');
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setCleanLimit(limit); setCleanMessage(''); }
      else setCleanMessage(e instanceof Error ? e.message : 'Could not start the clean-up.');
    }
    setBusy(false);
  }

  async function undoClean() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setBusy(true); setCleanMessage('');
    try {
      await undoClipClean(clip.id);
      const c = await fetchClips(id);
      setClips(c);
      setCleanMessage('Clean-up undone — the original clip is back.');
      setCleanPreview(null);
    } catch (e) { setCleanMessage(e instanceof Error ? e.message : 'Could not undo the clean-up.'); }
    setBusy(false);
  }

  // Poll the clean job until it finishes, then reload the clips
  // (the cleaned clip appears as a new clip in the list).
  useEffect(() => {
    if (!cleanJob || cleanJob.status === 'done' || cleanJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(cleanJob.id);
        setCleanJob(j);
        if (j.status === 'done') {
          const c = await fetchClips(id);
          setClips(c);
          setCleanMessage(j.message ?? 'Cleaned clip ready.');
        } else if (j.status === 'failed') {
          setCleanMessage(j.error ? `Clean-up failed: ${j.error}` : 'Clean-up failed — the original clip is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 4000);
    return () => clearInterval(t);
  }, [cleanJob, id]);

  // Speech enhancement — clearer speech for the selected clip.
  // Preview measures the audio first (noise floor, loudness) and
  // says what would change; Enhance renders a NEW clip and keeps
  // the original so the user can undo. Never charges minutes.
  async function startEnhancePreview() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setEnhanceMessage(''); setEnhanceLimit(null);
    try {
      const preview = await previewClipEnhance(clip.id);
      setEnhancePreview(preview);
    } catch (e) { setEnhanceMessage(e instanceof Error ? e.message : 'Could not check the audio.'); }
  }

  async function startEnhance() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setBusy(true); setEnhanceMessage(''); setEnhanceLimit(null);
    try {
      const res = await enhanceClip(clip.id);
      setEnhanceJob(res.job);
      setEnhanceMessage('Enhancement queued — making the speech clearer. The original clip stays untouched.');
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setEnhanceLimit(limit); setEnhanceMessage(''); }
      else setEnhanceMessage(e instanceof Error ? e.message : 'Could not start the enhancement.');
    }
    setBusy(false);
  }

  async function undoEnhance() {
    const clip = clips[previewIdx];
    if (!clip) return;
    setBusy(true); setEnhanceMessage('');
    try {
      await undoClipEnhance(clip.id);
      const c = await fetchClips(id);
      setClips(c);
      setEnhanceMessage('Enhancement undone — the original clip is back.');
      setEnhancePreview(null);
    } catch (e) { setEnhanceMessage(e instanceof Error ? e.message : 'Could not undo the enhancement.'); }
    setBusy(false);
  }

  // Poll the enhance job until it finishes, then reload the clips
  // (the enhanced clip appears as a new clip in the list).
  useEffect(() => {
    if (!enhanceJob || enhanceJob.status === 'done' || enhanceJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(enhanceJob.id);
        setEnhanceJob(j);
        if (j.status === 'done') {
          const c = await fetchClips(id);
          setClips(c);
          setEnhanceMessage(j.message ?? 'Enhanced clip ready.');
        } else if (j.status === 'failed') {
          setEnhanceMessage(j.error ? `Enhancement failed: ${j.error}` : 'Enhancement failed — the original clip is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 4000);
    return () => clearInterval(t);
  }, [enhanceJob, id]);

  // Auto-edit — one-click clean-up of the whole video. Preview
  // shows what would be removed first; Create renders ONE edited
  // version and keeps the original so the user can discard it.
  // An auto-edit never re-transcribes and never charges minutes.
  async function loadAutoEdit() {
    try {
      const r = await fetchAutoEdit(id);
      setAutoEdit(r.auto_edit);
    } catch { /* no edited version yet — nothing to show */ }
    setAutoEditLoaded(true);
  }

  // Load the edited version once the analysis exists (the box only
  // shows with an analysis).
  useEffect(() => {
    if (!analysis || autoEditLoaded) return;
    loadAutoEdit();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysis, autoEditLoaded, id]);

  async function startAutoEditPreview() {
    setAutoMessage(''); setAutoLimit(null);
    try {
      const preview = await previewAutoEdit(id, {
        remove_silence: autoSilence, remove_fillers: autoFillers, strength: autoStrength,
      });
      setAutoPreview(preview);
    } catch (e) { setAutoMessage(e instanceof Error ? e.message : 'Could not preview the auto-edit.'); }
  }

  async function startAutoEditJob() {
    setBusy(true); setAutoMessage(''); setAutoLimit(null);
    try {
      const res = await startAutoEdit(id, {
        remove_silence: autoSilence, remove_fillers: autoFillers, strength: autoStrength,
      });
      setAutoJob(res.job);
      setAutoMessage('Auto-edit queued — building the edited video. The original stays untouched.');
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setAutoLimit(limit); setAutoMessage(''); }
      else setAutoMessage(e instanceof Error ? e.message : 'Could not start the auto-edit.');
    }
    setBusy(false);
  }

  async function acceptAutoEditVersion() {
    setBusy(true); setAutoMessage('');
    try {
      const r = await acceptAutoEdit(id);
      setAutoEdit(r.auto_edit);
      setAutoMessage('Edited version kept — the original video is unchanged.');
    } catch (e) { setAutoMessage(e instanceof Error ? e.message : 'Could not keep the edited version.'); }
    setBusy(false);
  }

  async function discardAutoEditVersion() {
    setBusy(true); setAutoMessage('');
    try {
      await discardAutoEdit(id);
      setAutoEdit(null); setAutoEditUrl(''); setAutoPreview(null);
      setAutoMessage('Edited version discarded — the original video is unchanged.');
    } catch (e) { setAutoMessage(e instanceof Error ? e.message : 'Could not discard the edited version.'); }
    setBusy(false);
  }

  // Poll the auto-edit job until it finishes, then load the edited version.
  useEffect(() => {
    if (!autoJob || autoJob.status === 'done' || autoJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(autoJob.id);
        setAutoJob(j);
        if (j.status === 'done') {
          const r = await fetchAutoEdit(id);
          setAutoEdit(r.auto_edit);
          setAutoMessage(j.message ?? 'Edited video ready.');
        } else if (j.status === 'failed') {
          setAutoMessage(j.error ? `Auto-edit failed: ${j.error}` : 'Auto-edit failed — the original video is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 4000);
    return () => clearInterval(t);
  }, [autoJob, id]);

  // Edited-version preview player: load it as a blob URL.
  useEffect(() => {
    if (!autoEdit) { setAutoEditUrl(''); return; }
    let alive = true;
    fetchMediaBlob(autoEdit.video_url)
      .then((url) => { if (alive) setAutoEditUrl(url); })
      .catch(() => { if (alive) setAutoEditUrl(''); });
    return () => { alive = false; setAutoEditUrl((u) => { if (u) URL.revokeObjectURL(u); return ''; }); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoEdit]);

  // Speech enhancement — clearer speech for the whole video.
  // Preview measures the audio first (noise floor, loudness) and
  // says what would change; Create renders ONE enhanced version
  // and keeps the original so the user can discard it. Enhancement
  // needs no analysis and never charges minutes.
  async function loadProjectEnhance() {
    try {
      const r = await fetchProjectEnhance(id);
      setProjectEnhance(r.enhancement);
    } catch { /* no enhanced version yet — nothing to show */ }
    setProjectEnhanceLoaded(true);
  }

  // Load the enhanced version once the video is ready (the box
  // shows with a ready project — no analysis needed).
  useEffect(() => {
    if (!project || projectEnhanceLoaded) return;
    loadProjectEnhance();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project, projectEnhanceLoaded, id]);

  async function startProjectEnhancePreview() {
    setProjectEnhanceMessage(''); setProjectEnhanceLimit(null);
    try {
      const preview = await previewProjectEnhance(id);
      setProjectEnhancePreview(preview);
    } catch (e) { setProjectEnhanceMessage(e instanceof Error ? e.message : 'Could not check the audio.'); }
  }

  async function startProjectEnhanceJob() {
    setBusy(true); setProjectEnhanceMessage(''); setProjectEnhanceLimit(null);
    try {
      const res = await startProjectEnhance(id);
      setProjectEnhanceJob(res.job);
      setProjectEnhanceMessage('Enhancement queued — making the speech clearer. The original video stays untouched.');
    } catch (e) {
      const limit = parseLimitDetail(e);
      if (limit && limit.code) { setProjectEnhanceLimit(limit); setProjectEnhanceMessage(''); }
      else setProjectEnhanceMessage(e instanceof Error ? e.message : 'Could not start the enhancement.');
    }
    setBusy(false);
  }

  async function acceptProjectEnhanceVersion() {
    setBusy(true); setProjectEnhanceMessage('');
    try {
      const r = await acceptProjectEnhance(id);
      setProjectEnhance(r.enhancement);
      setProjectEnhanceMessage('Enhanced version kept — the original video is unchanged.');
    } catch (e) { setProjectEnhanceMessage(e instanceof Error ? e.message : 'Could not keep the enhanced version.'); }
    setBusy(false);
  }

  async function discardProjectEnhanceVersion() {
    setBusy(true); setProjectEnhanceMessage('');
    try {
      await discardProjectEnhance(id);
      setProjectEnhance(null); setProjectEnhanceUrl(''); setProjectEnhancePreview(null);
      setProjectEnhanceMessage('Enhanced version discarded — the original video is unchanged.');
    } catch (e) { setProjectEnhanceMessage(e instanceof Error ? e.message : 'Could not discard the enhanced version.'); }
    setBusy(false);
  }

  // Poll the project enhance job until it finishes, then load the enhanced version.
  useEffect(() => {
    if (!projectEnhanceJob || projectEnhanceJob.status === 'done' || projectEnhanceJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const { fetchJobProgress } = await import('@/lib/api');
        const j = await fetchJobProgress(projectEnhanceJob.id);
        setProjectEnhanceJob(j);
        if (j.status === 'done') {
          const r = await fetchProjectEnhance(id);
          setProjectEnhance(r.enhancement);
          setProjectEnhanceMessage(j.message ?? 'Enhanced video ready.');
        } else if (j.status === 'failed') {
          setProjectEnhanceMessage(j.error ? `Enhancement failed: ${j.error}` : 'Enhancement failed — the original video is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 4000);
    return () => clearInterval(t);
  }, [projectEnhanceJob, id]);

  // Enhanced-version preview player: load it as a blob URL.
  useEffect(() => {
    if (!projectEnhance) { setProjectEnhanceUrl(''); return; }
    let alive = true;
    fetchMediaBlob(projectEnhance.video_url)
      .then((url) => { if (alive) setProjectEnhanceUrl(url); })
      .catch(() => { if (alive) setProjectEnhanceUrl(''); });
    return () => { alive = false; setProjectEnhanceUrl((u) => { if (u) URL.revokeObjectURL(u); return ''; }); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectEnhance]);

  // Poll the YouTube publish job until YouTube confirms it (or it fails).
  useEffect(() => {
    if (!ytJob || ytJob.status === 'published' || ytJob.status === 'failed') return;
    const t = setInterval(async () => {
      try {
        const j = await fetchPublishJob(ytJob.id);
        setYtJob(j);
        setYtJobs((prev) => prev.map((x) => (x.id === j.id ? j : x)));
        if (j.status === 'published') {
          setPublishMessage(j.forced_private
            ? `Published to YouTube as private: ${j.platform_url ?? ''} — your video was uploaded as private because ShortSage is awaiting YouTube approval.`
            : `Published to YouTube: ${j.platform_url ?? ''}`);
        } else if (j.status === 'failed') {
          setPublishMessage(j.error_message ? `YouTube upload failed: ${j.error_message}` : 'YouTube upload failed — try again with Retry.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 3000);
    return () => clearInterval(t);
  }, [ytJob]);

  async function retryYtJob(job: PublishJob) {
    setPublishingId(job.clip_id); setPublishMessage('');
    try {
      const j = await retryPublishJob(job.id);
      setYtJob(j);
      setYtJobs((prev) => prev.map((x) => (x.id === j.id ? j : x)));
      setPublishMessage('Upload re-queued — YouTube is processing it now.');
    } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not retry the upload.'); }
    setPublishingId(null);
  }

  async function retryPubJob(job: PublishJob) {
    setPublishingId(job.clip_id); setPublishMessage('');
    try {
      const j = await retryPublishJob(job.id);
      setPubJob(j);
      setPubJobs((prev) => prev.map((x) => (x.id === j.id ? j : x)));
      setPublishMessage('Upload re-queued — the platform is processing it now.');
    } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not retry the upload.'); }
    setPublishingId(null);
  }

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
      const res = await combineClips(project.id, { clip_ids: ids, title: combineTitle.trim() || undefined, transition: combineTransition });
      setCombineJob(res.job);
      setCombineMessage(`Combine queued — joining ${ids.length} clips into one video.`);
    } catch (e) { setCombineMessage(e instanceof Error ? e.message : 'Could not start the combine.'); }
    setBusy(false);
  }

  // YouTube auto-post (Phase 2): a dialog, not a one-tap post. The
  // user picks the title, description, hashtags and visibility and
  // presses Publish for this clip — the server queues a job and
  // only marks it published when YouTube confirms the upload.
  async function openPublishForm(clip: RenderedClip, platform: 'instagram' | 'facebook' | 'tiktok' | 'youtube') {
    setPublishForm({ clipId: clip.id, platform }); setPublishMessage('');
    // Phase 7 (§5.6 / §11.5): a project in a TEAM workspace publishes
    // through the WORKSPACE's connected accounts only — never the
    // acting member's personal account. A personal-workspace
    // project keeps the existing per-user behaviour. The kind comes
    // from the workspace summary (one call, on this user action
    // only — never on page load); the workspace account NAME comes
    // from the workspace connections list, so the form names the
    // real account instead of a generic label. When no workspace
    // account is connected for that platform the form says so
    // plainly and points at the workspace page — the button is
    // never hidden and no disabled state is invented; the server
    // is the real gate and answers honestly at publish time
    // (501 when not connected, 403 when the member may not post).
    const wsNote = 'This project is in a team workspace — it publishes through the workspace’s connected account, not your personal account.';
    const wsNotConnected = (label: string) => `No ${label} account is connected for this workspace yet — connect one on the workspace page first.`;
    let teamWorkspace = false;
    const wsId = project?.workspace_id ?? null;
    if (wsId) {
      try {
        const summary = await fetchWorkspaceSummary(wsId);
        teamWorkspace = summary.workspace.kind === 'team';
      } catch { teamWorkspace = false; }
    }
    if (platform === 'youtube') {
      setYtTitle(clip.title);
      setYtDescription('');
      setYtTags('');
      setYtPrivacy('private');
      setYtAccount('');
      setYtAuditStatus('pending');
      setYtPlanOk(null);
      setYtJobs([]);
      setYtJob(null);
      try {
        const jobs = await fetchClipPublishJobs(clip.id);
        setYtJobs(jobs.jobs);
        setYtAuditStatus(jobs.youtube_audit_status);
        setYtPlanOk(jobs.plan_auto_post_enabled);
        if (teamWorkspace) {
          const wsConns = wsId ? await listWorkspaceConnections(wsId) : [];
          const yt = wsConns.find((c) => c.provider === 'youtube' && c.status === 'connected');
          setYtAccount(yt ? (yt.account_name || 'The workspace’s connected YouTube account') : '');
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('YouTube publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips to YouTube.');
          else if (!yt) setPublishMessage(wsNotConnected('YouTube'));
          else setPublishMessage(wsNote);
        } else {
          const conns = await fetchConnections();
          const yt = conns.find((c) => c.provider === 'youtube' && c.status === 'connected');
          setYtAccount(yt ? (yt.account_name || 'Your connected YouTube account') : '');
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('YouTube publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips to YouTube.');
          else if (!yt) setPublishMessage('No YouTube account is connected — connect your YouTube account in Settings first.');
        }
      } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not check YouTube status.'); }
      return;
    }
    if (platform === 'instagram') {
      // Phase 3: the user's OWN Instagram account (connected in
      // Settings via Meta), published through a job — never the
      // owner's account, never synchronously.
      setPubCaption(clip.title); setPubTags('');
      setPubJob(null); setPubJobs([]); setSchedMode('now'); setSchedDateTime('');
      try {
        const jobs = await fetchClipPublishJobs(clip.id);
        setPubJobs(jobs.jobs.filter((j) => j.platform === 'instagram'));
        setIgReviewStatus(jobs.instagram_review_status);
        setSchedPlanOk(jobs.plan_scheduler_enabled);
        setSchedMax(jobs.max_scheduled_posts);
        setSchedCount(jobs.scheduled_count);
        if (teamWorkspace) {
          const wsConns = wsId ? await listWorkspaceConnections(wsId) : [];
          const ig = wsConns.find((c) => c.provider === 'instagram' && c.status === 'connected');
          setIgConnName(ig ? (ig.account_name || 'The workspace’s connected Instagram account') : '');
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('Instagram publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips.');
          else if (!ig) setPublishMessage(wsNotConnected('Instagram'));
          else setPublishMessage(wsNote);
        } else {
          const conns = await fetchConnections();
          const ig = conns.find((c) => c.provider === 'instagram' && c.status === 'connected');
          setIgConnName(ig ? (ig.account_name || 'Your connected Instagram account') : '');
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('Instagram publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips.');
          else if (!ig) setPublishMessage('No Instagram account is connected — connect your Instagram professional account in Settings first (it needs a Facebook Page linked to it).');
        }
      } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not check Instagram status.'); }
    } else if (platform === 'tiktok') {
      setTtTitle(clip.title);
      setTtPrivacy('SELF_ONLY');
      setTtCommercial(false); setTtMusicConsent(true); setTtIsAigc(false);
      setPubJob(null); setPubJobs([]); setSchedMode('now'); setSchedDateTime('');
      try {
        const jobs = await fetchClipPublishJobs(clip.id);
        setPubJobs(jobs.jobs.filter((j) => j.platform === 'tiktok'));
        setTtAuditStatus(jobs.tiktok_audit_status);
        setSchedPlanOk(jobs.plan_scheduler_enabled);
        setSchedMax(jobs.max_scheduled_posts);
        setSchedCount(jobs.scheduled_count);
        if (teamWorkspace) {
          const wsConns = wsId ? await listWorkspaceConnections(wsId) : [];
          const tt = wsConns.find((c) => c.provider === 'tiktok' && c.status === 'connected');
          setTtConnected(!!tt);
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('TikTok publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips.');
          else if (!tt) setPublishMessage(wsNotConnected('TikTok'));
          else {
            setPublishMessage(wsNote);
            try {
              const info = await workspaceTiktokCreatorInfo(wsId ?? '');
              setTtCreator(info.creator_info);
              setTtPrivacy(info.creator_info.privacy_level_options.includes('SELF_ONLY') ? 'SELF_ONLY' : info.creator_info.privacy_level_options[0]);
            } catch { setTtCreator(null); }
          }
        } else {
          const conns = await fetchConnections();
          const tt = conns.find((c) => c.provider === 'tiktok' && c.status === 'connected');
          setTtConnected(!!tt);
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('TikTok publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips.');
          else if (!tt) setPublishMessage('No TikTok account is connected — connect your TikTok account in Settings first.');
          else {
            try {
              const info = await fetchTikTokCreatorInfo();
              setTtCreator(info.creator_info);
              setTtPrivacy(info.creator_info.privacy_level_options.includes('SELF_ONLY') ? 'SELF_ONLY' : info.creator_info.privacy_level_options[0]);
            } catch { setTtCreator(null); }
          }
        }
      } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not check TikTok status.'); }
    } else {
      // Phase 3: the user's OWN Facebook Page (connected in Settings
      // via Meta), published through a job.
      setFbCaption(clip.title); setPubCaption(''); setPubTags('');
      setPubJob(null); setPubJobs([]); setSchedMode('now'); setSchedDateTime('');
      try {
        const jobs = await fetchClipPublishJobs(clip.id);
        setPubJobs(jobs.jobs.filter((j) => j.platform === 'facebook'));
        setFbReviewStatus(jobs.facebook_review_status);
        setSchedPlanOk(jobs.plan_scheduler_enabled);
        setSchedMax(jobs.max_scheduled_posts);
        setSchedCount(jobs.scheduled_count);
        if (teamWorkspace) {
          const wsConns = wsId ? await listWorkspaceConnections(wsId) : [];
          const fb = wsConns.find((c) => c.provider === 'facebook' && c.status === 'connected');
          setFbConnected(!!fb);
          // The workspace has exactly one connected Page: its id is
          // the connection's account_id, its name the account_name.
          // The publish job defaults to that Page server-side; the
          // form sends it along so the Page picker shows the real
          // Page instead of an empty list.
          setFbPages(fb && fb.account_id ? [{ id: fb.account_id, name: fb.account_name || 'Workspace Page' }] : []);
          setFbPageId(fb?.account_id ?? '');
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('Facebook publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips.');
          else if (!fb) setPublishMessage(wsNotConnected('Facebook'));
          else setPublishMessage(wsNote);
        } else {
          const conns = await fetchConnections();
          const fb = conns.find((c) => c.provider === 'facebook' && c.status === 'connected');
          setFbConnected(!!fb);
          if (jobs.plan_auto_post_enabled === false) setPublishMessage('Facebook publishing is not included in your plan — upgrade to Creator or Studio Pro to publish clips.');
          else if (!fb) setPublishMessage('No Facebook account is connected — connect your Facebook account and pick a Page in Settings first.');
          else {
            try {
              const pages = await metaPages('facebook');
              setFbPages(pages.map((p) => ({ id: p.id, name: p.name })));
              setFbPageId(pages[0]?.id ?? '');
              if (!pages.length) setPublishMessage('No Facebook Pages found — create a Page in Facebook first, then connect again.');
            } catch { setFbPages([]); }
          }
        }
      } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not check Facebook status.'); }
    }
  }

  async function submitPublishForm(clip: RenderedClip) {
    if (!publishForm) return;
    setPublishingId(clip.id); setPublishMessage('');
    try {
      // Scheduling (any platform): the job is created for later and
      // the worker posts it when its time comes.
      const wantSchedule = schedMode === 'schedule' && schedOn;
      const scheduledFor = wantSchedule && schedDateTime
        ? new Date(schedDateTime).toISOString()
        : undefined;
      if (wantSchedule && !schedDateTime) {
        setPublishMessage('Pick a date and time to schedule the post for.');
        setPublishingId(null);
        return;
      }
      if (publishForm.platform === 'youtube') {
        if (wantSchedule) {
          const tags = ytTags.split(',').map((t) => t.trim().replace(/^#+/, '')).filter(Boolean).slice(0, 30);
          const res = await scheduleClip(clip.id, {
            platform: 'youtube', title: ytTitle.trim() || clip.title,
            description: ytDescription.trim(), privacy: ytPrivacy, tags,
            scheduled_for: scheduledFor, timezone: schedTimezone,
          });
          setYtJob(res.job);
          setYtJobs((prev) => [res.job, ...prev.filter((j) => j.id !== res.job.id)]);
          setPublishMessage(res.message ?? 'Scheduled.');
          setPublishingId(null);
          return;
        }
        // The dialog stays open: the job status (queued / uploading /
        // published with the link / failed with Retry) shows here.
        const tags = ytTags.split(',').map((t) => t.trim().replace(/^#+/, '')).filter(Boolean).slice(0, 30);
        const res = await publishClipToYoutube(clip.id, {
          title: ytTitle.trim() || clip.title,
          description: ytDescription.trim(),
          privacy: ytPrivacy,
          tags,
        });
        setYtJob(res.job);
        setYtJobs((prev) => [res.job, ...prev.filter((j) => j.id !== res.job.id)]);
        setPublishMessage(res.deferred
          ? (res.message ?? 'YouTube quota is used up — your clip is queued for the next reset.')
          : 'Upload queued — YouTube is processing it now.');
        setPublishingId(null);
        return;
      }
      // Phase 3: Instagram / Facebook / TikTok go through the same
      // job queue as YouTube (queued / uploading / processing /
      // published with the link / failed with Retry). Nothing is
      // marked published until the platform confirms it.
      const tags = pubTags.split(',').map((t) => t.trim().replace(/^#+/, '')).filter(Boolean).slice(0, 30);
      const description = (publishForm.platform === 'instagram' || publishForm.platform === 'facebook')
        ? (pubCaption.trim() || clip.title)
        : '';
      const title = publishForm.platform === 'tiktok' ? (ttTitle.trim() || clip.title) : (clip.title);
      const privacy = publishForm.platform === 'tiktok' ? ttPrivacy : 'public';
      const body = {
        platform: publishForm.platform,
        title, description, tags, privacy,
        page_id: publishForm.platform === 'facebook' ? (fbPageId || undefined) : undefined,
        commercial_content: publishForm.platform === 'tiktok' ? ttCommercial : undefined,
        music_consent: publishForm.platform === 'tiktok' ? ttMusicConsent : undefined,
        is_aigc: publishForm.platform === 'tiktok' ? ttIsAigc : undefined,
        scheduled_for: scheduledFor, timezone: schedTimezone,
        idempotency_key: undefined,
      };
      const res = wantSchedule
        ? await scheduleClip(clip.id, body)
        : await publishClip(clip.id, body);
      setPubJob(res.job);
      setPubJobs((prev) => [res.job, ...prev.filter((j) => j.id !== res.job.id)]);
      setPublishMessage(res.deferred
        ? (res.message ?? 'The daily limit is used up — your clip is queued for the next reset.')
        : wantSchedule
          ? (res.message ?? 'Scheduled.')
          : 'Upload queued — the platform is processing it now. Nothing is marked published until it confirms.');
    } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not publish this clip.'); }
    setPublishingId(null);
  }

  // Poll the current non-YouTube publish job until it finishes.
  useEffect(() => {
    if (!pubJob || pubJob.status === 'published' || pubJob.status === 'failed' || pubJob.status === 'cancelled' || pubJob.status === 'scheduled') return;
    const t = setInterval(async () => {
      try {
        const j = await fetchPublishJob(pubJob.id);
        setPubJob(j);
        setPubJobs((prev) => prev.map((p) => (p.id === j.id ? j : p)));
      } catch { /* keep polling until the next tick */ }
    }, 3000);
    return () => clearInterval(t);
  }, [pubJob]);

  async function cancelPubJob(job: PublishJob) {
    try {
      const cancelled = await cancelPublishJob(job.id);
      setPubJob(cancelled);
      setPubJobs((prev) => prev.map((p) => (p.id === cancelled.id ? cancelled : p)));
      setPublishMessage('Scheduled post cancelled.');
    } catch (e) { setPublishMessage(e instanceof Error ? e.message : 'Could not cancel this post.'); }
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
    }, 4000);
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

  // One-call page load (rate-limit self-429 fix, 2026-11-26): the
  // project page used to fire ~11 separate reads on mount (project,
  // plans, ratio, analysis, Pro-wait, clips, combined, flags,
  // recipes, transcription quality, caption style) plus the per-clip
  // editors — ~40 calls in 30 s, which tripped the Free 60/min
  // general limit and half-loaded the page. GET /api/projects/{id}/
  // bootstrap returns all of it in ONE request; the state-setting
  // below is unchanged, and each optional piece still degrades the
  // same way (no analysis yet -> the Analyse button; never waited
  // -> no wait box; no clips -> empty list).
  useEffect(() => {
    (async () => {
      let b: Awaited<ReturnType<typeof fetchProjectBootstrap>> | null = null;
      try {
        b = await fetchProjectBootstrap(id);
      } catch (e) { setError(e instanceof Error ? e.message : 'Could not load this project.'); return; }
      const p = b.project;
      setProject(p);
      setPlan(b.plan);
      // Recipes: a stored recipe's clean-up defaults become what
      // the clean-up and auto-edit boxes start with.
      if (p.clean_remove_silence != null) { setCleanSilence(p.clean_remove_silence); setAutoSilence(p.clean_remove_silence); }
      if (p.clean_remove_fillers != null) { setCleanFillers(p.clean_remove_fillers); setAutoFillers(p.clean_remove_fillers); }
      if (p.clean_strength) { setCleanStrength(p.clean_strength); setAutoStrength(p.clean_strength); }
      setChoice(p.retention_days === null ? 'null' : String(p.retention_days));
      setNewName(p.name);
      // A real upload job (Phase 2) shows its live progress here —
      // the demo button below is only for projects without one.
      if (p.job_id) setJobId(p.job_id);
      setRatio(b.ratio?.ratio ?? '9:16');
      if (b.analysis) {
        const a = b.analysis;
        setAnalysis(a);
        setClipMax(p.max_clip_sec ?? a.max_clip_sec ?? 60);
        setSelectedIdx(a.highlights.map((_, i) => i));
        // Default captions to the video's own language — all plans
        // include all languages, so no plan check here.
        const lang = (a.language || 'en').toLowerCase();
        setCaptionLang(lang);
      }
      // Pro wait restore: a reload while a Pro job is waiting brings
      // the choice box back (the job id comes from the wait record).
      if (b.pro_wait && b.pro_wait.status === 'waiting') {
        setProWait(b.pro_wait);
        try {
          const { fetchJobProgress } = await import('@/lib/api');
          setAnalysisJob(await fetchJobProgress(b.pro_wait.job_id));
        } catch { /* job gone (server restart) — the box still shows; Check now explains */ }
      }
      setClips(b.clips);
      if (b.clips.length > 0) { setTrimStart(String(b.clips[0].start)); setTrimEnd(String(b.clips[0].end)); }
      setCombined(b.combined);
      setFlags(b.flags);
      setRecipes(b.recipes);
      setQualityState(b.transcription_quality);
      setQuality(b.transcription_quality.default_quality);
      setCaptionStyle(b.caption_style);
    })();
  }, [id]);

  // Caption font picker: is this user an admin (allowed to change the
  // language's font), and what font file does the chosen caption
  // language currently use? Non-admins get a preview-only picker.
  useEffect(() => {
    (async () => {
      try { const me = await adminMe(); setIsAdmin(!!me.email); }
      catch { setIsAdmin(false); }
    })();
  }, []);
  useEffect(() => {
    if (!captionEditorOpen) return;
    setPreviewFont(null);
    (async () => {
      try {
        const langs = await fetchCaptionLanguages();
        setCaptionLangFontFile(langs.find((l) => l.code === captionLang)?.font_file ?? null);
      } catch { setCaptionLangFontFile(null); }
    })();
  }, [captionEditorOpen, captionLang]);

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
    }, 4000);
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

  // ONE progress display for the active job: once analysis / render /
  // trim / combine starts, the finished upload block hides — a done
  // upload sitting above a still-running analysis reads as if the
  // whole pipeline finished (live incident 2026-11-23: "Finished
  // 100%" above "Transcribing 37%").
  const isActiveJob = (j: JobProgress | null) =>
    !!j && !['done', 'failed', 'cancelled'].includes(j.status);
  const laterJobActive = isActiveJob(analysisJob) || isActiveJob(renderJob) || isActiveJob(trimJob) || isActiveJob(combineJob);

  if (error && !project) return <div className="surface p-6"><p role="alert" className="text-red-300">{error}</p><p className="mt-2 text-sm text-[var(--ss-muted)]">Try the demo project: /dashboard/projects/demo</p></div>;
  if (!project) return <div className="surface p-6"><p className="text-[var(--ss-muted)]">Loading project…</p></div>;

  return (
    <div>
      <h1 className="page-title md:text-4xl">{project.name}</h1>
      <p className="mt-1 text-[var(--ss-muted)]">Status: {project.status} · Plan: {plan?.name ?? project.plan_slug}</p>

      <div className="surface mt-6 p-6">
        <h2 className="section-title">Source video</h2>
        {project.original_filename ? (
          <div className="mt-2 text-sm text-[var(--ss-muted)]">
            <p>File: {project.original_filename}{project.mime ? ` (${project.mime})` : ''}</p>
            <p className="mt-1">
              {project.duration_sec != null ? `Length: ${Math.round(project.duration_sec)}s` : 'Length: —'}
              {project.width && project.height ? ` · ${project.width}×${project.height}` : ''}
              {project.size_bytes != null ? ` · ${(project.size_bytes / (1024 * 1024)).toFixed(1)} MB` : ''}
              {project.storage_backend ? ` · stored on ${project.storage_backend}` : ''}
            </p>
            <button className="mt-2 inline-block text-sm font-medium text-brand underline" onClick={() => downloadFile(`/api/projects/${project.id}/download`, safeName(project.original_filename || project.name || 'original', 'mp4'))} disabled={downloading !== null}>
              {downloading ? 'Downloading…' : 'Download original video'}
            </button>
          </div>
        ) : (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">No video uploaded for this project yet — upload one from the dashboard.</p>
        )}
        <div className="mt-4 flex flex-col gap-3 sm:flex-row">
          <input
            type="text"
            value={newName}
            maxLength={200}
            onChange={(e) => setNewName(e.target.value)}
            aria-label="Project name"
            className="field flex-1"
          />
          <button className="btn-brand justify-center" onClick={saveName} disabled={busy}>{busy ? 'Saving…' : 'Rename project'}</button>
        </div>
        {renameMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{renameMessage}</p>}
      </div>

      {!laterJobActive && (
        <div className="mt-6">
          {jobId ? (
            <LiveProgress jobId={jobId} downloadHref={`/dashboard/projects/${project.id}`} />
          ) : (
            <div className="surface p-6">
              <h2 className="section-title">Live progress</h2>
              <p className="mt-2 text-sm text-[var(--ss-muted)]">While a video processes you see every real stage live — uploading, transcribing, AI finding highlights, rendering, subtitles — with the true percent, elapsed time and estimated time left. The percent only moves when real work finishes; it is never a fake timer.</p>
              <button className="btn-brand mt-4 justify-center" onClick={startDemoJob} disabled={busy}>{busy ? 'Starting…' : 'Start a live demo job'}</button>
              {jobError && <p role="alert" className="mt-3 text-sm text-red-300">{jobError}</p>}
            </div>
          )}
        </div>
      )}

      <div className="surface mt-6 p-6">
        <h2 className="section-title">Transcript &amp; highlights</h2>
        {project.original_filename && (project.status === 'ready' || project.status === 'analysed') && (
          <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
            <p className="text-sm font-medium">Recipes — one-tap presets</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">Pick a recipe and ShortSage sets the clip length and clean-up for you. You can change any of these below, or re-analyse to pick highlights at the new length.</p>
            {recipes.length > 0 && (
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                {recipes.map((r) => (
                  <button key={r.slug} type="button" onClick={() => applyRecipeChoice(r.slug)} disabled={busy}
                    className={`rounded-lg border p-3 text-left text-sm ${appliedRecipe?.slug === r.slug ? 'border-[var(--ss-accent)] bg-brand-soft' : 'border-[var(--ss-line)]'}`}>
                    <span className="font-medium">{r.name}{appliedRecipe?.slug === r.slug ? ' · Applied' : ''}</span>
                    <span className="block text-xs text-[var(--ss-muted)]">{r.description}</span>
                    <span className="mt-1 block text-xs text-[var(--ss-faint)]">Clips up to {r.settings.max_clip_sec}s · {r.settings.remove_silence ? 'silences removed' : 'silences kept'} · {r.settings.remove_fillers ? 'filler words removed' : 'filler words kept'} · {r.settings.strength} clean-up</span>
                  </button>
                ))}
              </div>
            )}
            {recipeMessage && <p role="status" className="mt-2 text-sm text-green-300">{recipeMessage}</p>}
          </div>
        )}
        {project.original_filename && (project.status === 'ready' || project.status === 'analysed') && (
          <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
            <p className="text-sm font-medium">Clip length — max seconds per clip</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {[15, 30, 60, 90, 120, 180].map((s) => (
                <button key={s} type="button" onClick={() => saveClipDuration(s)} disabled={busy}
                  className={`rounded-lg border px-3 py-1 text-sm ${clipMax === s ? 'border-[var(--ss-accent)] bg-brand-soft text-brand' : 'border-[var(--ss-line)] text-[var(--ss-muted)]'}`}>{s}s</button>
              ))}
            </div>
            {analysis?.recommended_max_clip_sec != null && analysis?.recommended_reason && (
              <p className="mt-2 text-sm text-[var(--ss-muted)]">Recommended for best accuracy: <strong>{analysis.recommended_max_clip_sec}s</strong> — {analysis.recommended_reason}</p>
            )}
            {analysis && (
              <button className="btn-outline mt-3 justify-center" onClick={() => startAnalysis()} disabled={busy}>Re-analyse at {clipMax}s</button>
            )}
            {analysis && qualityPicker()}
            {clipMaxMessage && <p role="status" className="mt-2 text-sm text-green-300">{clipMaxMessage}</p>}
            <p className="mt-2 text-xs text-[var(--ss-faint)]">Changing the length and re-analysing re-picks highlights at the new length. Renders never exceed it — a saved clip longer than the max is refused, not silently cut.</p>
          </div>
        )}
        {!project.original_filename ? (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">Upload a video first — analysis starts from the uploaded file.</p>
        ) : project.status !== 'ready' && project.status !== 'analysed' ? (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">The video is still being checked — analysis unlocks once it is ready.</p>
        ) : !analysis && !analysisJob ? (
          <div>
            {proWait?.status === 'waiting' && proWaitBox()}
            <p className="mt-2 text-sm text-[var(--ss-muted)]">Transcription runs on this server and is free. It detects the language from the audio itself, in every language, and then AI finds the best moments as highlight clips. You pick the final clips; nothing renders until you choose.</p>
            {qualityPicker()}
            <button className="btn-brand mt-4 justify-center" onClick={() => startAnalysis()} disabled={busy}>{busy ? 'Starting…' : 'Analyse this video'}</button>
          </div>
        ) : analysisJob && analysisJob.status !== 'done' && analysisJob.status !== 'failed' && analysisJob.status !== 'cancelled' ? (
          <div>
            {analysisJob.status === 'waiting_for_pro'
              ? (proWaitBox() ?? <p className="mt-2 text-sm text-[var(--ss-muted)]">Waiting for ShortSage Pro…</p>)
              : <LiveProgress jobId={analysisJob.id} downloadHref={`/dashboard/projects/${project.id}`} />}
          </div>
        ) : analysis ? (
          <div>
            <p className="mt-2 text-sm text-[var(--ss-muted)]">
              Language: <strong>{analysis.language}</strong>
              {analysis.language_forced && <> · forced — detection bypassed</>}
              {analysis.ai_status === 'not_configured' && <> · AI highlights are not set up yet — the transcript below is ready, and you can pick your own clips.</>}
              {analysis.ai_status === 'configured' && analysis.highlights.length > 0 && <> · {analysis.highlights.length} AI highlights found (max {analysis.max_clips} on your plan).</>}
            </p>
            {analysis.language_note && (
              <p className="mt-1 text-sm text-[var(--ss-muted)]">{analysis.language_note}</p>
            )}
            {analysis.lite_accuracy_notice && (
              <p className="mt-1 text-sm text-[var(--ss-muted)]">This script was made with ShortSage Lite, so it may not be fully accurate.</p>
            )}
            {analysis.needs_language_choice && (
              <div role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4">
                <p className="text-sm font-medium text-amber-300">We could not tell the language confidently.</p>
                <p className="mt-1 text-sm text-[var(--ss-muted)]">
                  Detected <strong>{analysis.language}</strong> at {Math.round((analysis.language_probability ?? 0) * 100)}% confidence
                  (below the {Math.round((analysis.language_confidence_threshold ?? 0.8) * 100)}% bar), so no highlights were made — the transcript below may be in the wrong language. Pick the real language and re-analyse; detection is bypassed for the re-run.
                </p>
                <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
                  <CaptionLanguageSelector value={langChoice} onChange={setLangChoice} source="transcription" />
                  <button className="btn-brand justify-center" onClick={() => startAnalysis(langChoice)} disabled={busy}>{busy ? 'Starting…' : 'Re-analyse in this language'}</button>
                </div>
              </div>
            )}
            {analysis.ai_error && <p role="alert" className="mt-2 text-sm text-amber-300">AI highlights failed: {analysis.ai_error} — the transcript is still ready below.</p>}
            {analysis.highlights.length > 0 && (
              <div className="mt-4 space-y-2">
                {viralityOn && analysis.highlights.some((c) => (c.virality_score ?? c.score) != null) && (
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-[var(--ss-muted)]">Sort:</span>
                    <button className={`rounded-lg border px-3 py-1 ${highlightSort === 'score' ? 'border-[var(--ss-accent)] bg-brand-soft text-brand' : 'border-[var(--ss-line)] text-[var(--ss-muted)]'}`} onClick={() => setHighlightSort('score')}>Best first (virality score)</button>
                    <button className={`rounded-lg border px-3 py-1 ${highlightSort === 'time' ? 'border-[var(--ss-accent)] bg-brand-soft text-brand' : 'border-[var(--ss-line)] text-[var(--ss-muted)]'}`} onClick={() => setHighlightSort('time')}>In video order</button>
                  </div>
                )}
                {analysis.highlights
                  .map((clip, orig) => ({ clip, orig }))
                  .sort((a, b) => highlightSort === 'score'
                    ? ((b.clip.virality_score ?? b.clip.score ?? -1) - (a.clip.virality_score ?? a.clip.score ?? -1)) || a.clip.start - b.clip.start
                    : a.clip.start - b.clip.start)
                  .map(({ clip, orig: i }) => (
                  <label key={i} className="flex items-start gap-3 rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={selectedIdx.includes(i)}
                      onChange={(e) => setSelectedIdx(e.target.checked ? [...selectedIdx, i] : selectedIdx.filter((x) => x !== i))}
                    />
                    <span>
                      <span className="font-medium">{clip.title}</span>
                      {viralityOn && (clip.virality_score ?? clip.score) != null && (
                        <span title="This is an AI estimate and does not guarantee views." className={`ml-2 inline-block cursor-help rounded-lg border px-2 py-0.5 text-xs font-semibold ${viralityBadgeClass(clip.virality_score ?? clip.score ?? 0)}`}>Virality {(clip.virality_score ?? clip.score)} · AI estimate</span>
                      )}
                      {clip.emotion && (
                        <span title={clip.emotion_reason || undefined} className="ml-2 inline-block cursor-help rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] px-2 py-0.5 text-xs font-semibold text-[var(--ss-faint)]">{EMOTION_LABELS[clip.emotion] ?? 'Big moment'}</span>
                      )}
                      <span className="text-[var(--ss-muted)]"> · {fmtTime(clip.start)}–{fmtTime(clip.end)}</span>
                      {viralityOn && clip.hook_score != null && clip.context_score != null && clip.engagement_score != null && (
                        <span className="mt-2 block max-w-xs space-y-1" title="This is an AI estimate and does not guarantee views.">
                          {([['Hook', clip.hook_score], ['Context', clip.context_score], ['Engagement', clip.engagement_score]] as const).map(([label, value]) => (
                            <span key={label} className="flex items-center gap-2 text-xs text-[var(--ss-muted)]">
                              <span className="w-20 shrink-0">{label}</span>
                              <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--ss-raised)]">
                                <span className="block h-full rounded-full bg-[var(--ss-accent)]" style={{ width: `${value}%` }} />
                              </span>
                              <span className="w-6 shrink-0 text-right font-medium text-[var(--ss-faint)]">{value}</span>
                            </span>
                          ))}
                        </span>
                      )}
                      {clip.reason && <span className="block text-xs text-[var(--ss-faint)]">{clip.reason}</span>}
                      {clip.score_reason && <span className="block text-xs text-[var(--ss-faint)]">Why this score: {clip.score_reason}</span>}
                      {clip.clamped && <span className="block text-xs text-amber-300">Shortened to fit your {analysis.max_clip_sec ?? clipMax}s max clip length.</span>}
                    </span>
                  </label>
                ))}
              </div>
            )}
            {/* Prompt-to-clip — find a moment in plain words. */}
            <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
              <h3 className="text-base font-semibold">Find a moment…</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Describe the moment in plain words — for example “the part where he talks about money” — and ShortSage finds it in the transcript.</p>
              <div className="mt-3 flex flex-col gap-2 sm:flex-row">
                <input type="text" value={momentQuery} onChange={(e) => setMomentQuery(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') runMomentSearch(); }} placeholder="Find a moment…" aria-label="Find a moment in this video" className="field flex-1" />
                <button className="btn-brand justify-center" onClick={runMomentSearch} disabled={momentBusy}>{momentBusy ? 'Searching…' : 'Search'}</button>
              </div>
              {momentError && <p role="alert" className="mt-2 text-sm text-amber-300">{momentError}</p>}
              {momentResult && (
                <div className="mt-3">
                  {momentResult.message && <p role="status" className="text-sm text-[var(--ss-muted)]">{momentResult.message}</p>}
                  {momentResult.caption_font_status === 'unsupported' && momentResult.caption_font_note && <p className="mt-1 text-sm text-amber-300">{momentResult.caption_font_note}</p>}
                  {momentResult.matches.length > 0 && (
                    <div className="mt-2 space-y-2">
                      {momentResult.matches.map((m) => {
                        const alreadyAdded = analysis.highlights.some((c) => Math.abs(c.start - m.start) < 0.5 && Math.abs(c.end - m.end) < 0.5);
                        return (
                          <div key={`${m.start}-${m.end}`} className="flex items-start justify-between gap-3 rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                            <span>
                              <span className="font-medium">{m.title}</span>
                              <span className="text-[var(--ss-muted)]"> · {fmtTime(m.start)}–{fmtTime(m.end)}</span>
                              <span className="block text-xs text-[var(--ss-faint)]">{m.reason}</span>
                              <span className="block text-xs text-[var(--ss-muted)]">“{m.snippet}”</span>
                            </span>
                            <button className="btn-outline shrink-0" onClick={() => addMomentClip(m)} disabled={alreadyAdded}>{alreadyAdded ? 'In your clips' : 'Make a clip'}</button>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </div>
            {/* Auto-edit — one-click clean-up of the whole video. */}
            {autoEditOn && (
            <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
              <h3 className="text-base font-semibold">Auto-edit</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Removes silences and filler words from the whole video and makes one edited version. Your original video stays untouched — preview the edited version, then keep it or discard it.</p>
              {!autoEdit && (
                <>
                  <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
                    <label className="flex items-center gap-2 text-sm">
                      <input type="checkbox" className="h-4 w-4 accent-[var(--ss-accent)]" checked={autoSilence} onChange={(e) => { setAutoSilence(e.target.checked); setAutoPreview(null); }} />
                      Remove silences
                    </label>
                    <label className="flex items-center gap-2 text-sm">
                      <input type="checkbox" className="h-4 w-4 accent-[var(--ss-accent)]" checked={autoFillers} onChange={(e) => { setAutoFillers(e.target.checked); setAutoPreview(null); }} />
                      Remove filler words
                    </label>
                    <select aria-label="Auto-edit strength" className="field !w-auto" value={autoStrength} onChange={(e) => { setAutoStrength(e.target.value); setAutoPreview(null); }}>
                      <option value="gentle">Gentle</option>
                      <option value="normal">Normal</option>
                      <option value="strong">Strong</option>
                    </select>
                  </div>
                  {autoPreview && autoPreview.removed_seconds > 0 && (
                    <p role="status" className="mt-3 text-sm text-[var(--ss-muted)]">
                      {autoPreview.original_seconds.toFixed(1)}s → {autoPreview.cleaned_seconds.toFixed(1)}s. {autoPreview.silence_seconds.toFixed(1)}s of silence and {autoPreview.filler_seconds.toFixed(1)}s of filler words would be removed.
                      {autoPreview.filler_beta && ' Filler-word removal is limited for this language.'}
                    </p>
                  )}
                  {autoPreview && autoPreview.removed_seconds <= 0 && (
                    <p role="status" className="mt-3 text-sm text-[var(--ss-muted)]">{autoPreview.message || 'Nothing to remove — no silences or filler words were found in this video.'}</p>
                  )}
                  {autoPreview && autoPreview.warnings.map((w) => (
                    <p key={w} className="mt-1 text-sm text-amber-300">{w}</p>
                  ))}
                  <div className="mt-3 flex flex-col gap-2 sm:flex-row">
                    <button className="btn-outline justify-center" onClick={startAutoEditPreview} disabled={busy || (!autoSilence && !autoFillers)}>Check what would be removed</button>
                    <button className="btn-brand justify-center" onClick={startAutoEditJob} disabled={busy || (!autoSilence && !autoFillers)}>Create edited video</button>
                  </div>
                </>
              )}
              {autoJob && autoJob.status !== 'done' && autoJob.status !== 'failed' && (
                <div className="mt-4"><LiveProgress jobId={autoJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
              )}
              {autoEdit && (
                <div className="mt-3">
                  {autoEditUrl && (
                    <video src={autoEditUrl} controls preload="metadata" className="max-h-80 w-full rounded-lg bg-black" />
                  )}
                  <p className="mt-2 text-sm text-[var(--ss-muted)]">
                    {autoEdit.original_seconds.toFixed(1)}s → {autoEdit.cleaned_seconds.toFixed(1)}s. {autoEdit.silence_seconds.toFixed(1)}s of silence and {autoEdit.filler_seconds.toFixed(1)}s of filler words removed.
                    {autoEdit.status === 'preview' ? ' This is a preview — keep it or discard it.' : ' Kept as this project’s edited version.'}
                  </p>
                  {autoEdit.caption_font_status === 'unsupported' && autoEdit.caption_font_note && <p className="mt-1 text-sm text-amber-300">{autoEdit.caption_font_note}</p>}
                  {autoEdit.warnings.map((w) => (
                    <p key={w} className="mt-1 text-sm text-amber-300">{w}</p>
                  ))}
                  <div className="mt-3 flex flex-wrap gap-2">
                    {autoEdit.status === 'preview' && (
                      <button className="btn-brand justify-center" onClick={acceptAutoEditVersion} disabled={busy}>Keep this edited version</button>
                    )}
                    <button className="btn-outline justify-center" onClick={() => downloadFile(autoEdit.video_url, safeName(`${project?.name || 'video'}-edited`, 'mp4'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download video'}</button>
                    <button className="btn-outline justify-center" onClick={() => downloadFile(autoEdit.srt_url, safeName(`${project?.name || 'video'}-edited`, 'srt'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download subtitles'}</button>
                    <button className="btn-outline justify-center" onClick={discardAutoEditVersion} disabled={busy}>Discard</button>
                  </div>
                </div>
              )}
              {autoLimit && <LimitErrorNotice detail={autoLimit} />}
              {autoMessage && <p role="status" className="mt-2 text-sm text-[var(--ss-muted)]">{autoMessage}</p>}
            </div>
            )}
            {/* Enhance speech — clearer speech for the whole video. */}
            {enhanceOn && (
            <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
              <h3 className="text-base font-semibold">Enhance speech</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Makes the voice clearer across the whole video — background noise down, loudness evened out. Your original video stays untouched — preview the enhanced version, then keep it or discard it.</p>
              {!projectEnhance && (
                <>
                  {projectEnhancePreview && (
                    <p role="status" className="mt-3 text-sm text-[var(--ss-muted)]">
                      {projectEnhancePreview.nothing_to_do ? projectEnhancePreview.message : (<>{projectEnhancePreview.message} Background noise is {projectEnhancePreview.noise_dbfs.toFixed(1)} dBFS, loudness is {projectEnhancePreview.loudness_lufs.toFixed(1)} LUFS.</>)}
                    </p>
                  )}
                  {projectEnhancePreview && projectEnhancePreview.warnings.map((w) => (
                    <p key={w} className="mt-1 text-sm text-amber-300">{w}</p>
                  ))}
                  <div className="mt-3 flex flex-col gap-2 sm:flex-row">
                    <button className="btn-outline justify-center" onClick={startProjectEnhancePreview} disabled={busy}>Check the audio</button>
                    <button className="btn-brand justify-center" onClick={startProjectEnhanceJob} disabled={busy}>Create enhanced version</button>
                  </div>
                </>
              )}
              {projectEnhanceJob && projectEnhanceJob.status !== 'done' && projectEnhanceJob.status !== 'failed' && (
                <div className="mt-4"><LiveProgress jobId={projectEnhanceJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
              )}
              {projectEnhance && (
                <div className="mt-3">
                  {projectEnhanceUrl && (
                    <video src={projectEnhanceUrl} controls preload="metadata" className="max-h-80 w-full rounded-lg bg-black" />
                  )}
                  <p className="mt-2 text-sm text-[var(--ss-muted)]">
                    Background noise {projectEnhance.noise_dbfs.toFixed(1)} → {projectEnhance.noise_after_dbfs.toFixed(1)} dBFS, loudness {projectEnhance.loudness_lufs.toFixed(1)} → {projectEnhance.loudness_after_lufs.toFixed(1)} LUFS.
                    {projectEnhance.status === 'preview' ? ' This is a preview — keep it or discard it.' : ' Kept as this project’s enhanced version.'}
                  </p>
                  {projectEnhance.caption_font_status === 'unsupported' && projectEnhance.caption_font_note && <p className="mt-1 text-sm text-amber-300">{projectEnhance.caption_font_note}</p>}
                  {projectEnhance.warnings.map((w) => (
                    <p key={w} className="mt-1 text-sm text-amber-300">{w}</p>
                  ))}
                  <div className="mt-3 flex flex-wrap gap-2">
                    {projectEnhance.status === 'preview' && (
                      <button className="btn-brand justify-center" onClick={acceptProjectEnhanceVersion} disabled={busy}>Keep this enhanced version</button>
                    )}
                    <button className="btn-outline justify-center" onClick={() => downloadFile(projectEnhance.video_url, safeName(`${project?.name || 'video'}-enhanced`, 'mp4'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download video'}</button>
                    <button className="btn-outline justify-center" onClick={discardProjectEnhanceVersion} disabled={busy}>Discard</button>
                  </div>
                </div>
              )}
              {projectEnhanceLimit && <LimitErrorNotice detail={projectEnhanceLimit} />}
              {projectEnhanceMessage && <p role="status" className="mt-2 text-sm text-[var(--ss-muted)]">{projectEnhanceMessage}</p>}
            </div>
            )}
            {/* Media library — free music, sound effects and motion
                graphics for the whole video. Adding only saves to the
                list; Apply builds ONE library version of the whole
                video — preview it, then keep it or discard it. The
                original video is never touched. */}
            {mediaLibraryOn && (
            <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
              <MediaLibraryBox
                scope="project"
                scopeId={project.id}
                durationSec={project.duration_sec ?? 0}
                title={project.name || 'this video'}
                flags={flags}
              />
            </div>
            )}
            <div className="mt-4 flex flex-col gap-2 sm:flex-row">
              <input type="number" min={0} step="0.5" value={customStart} onChange={(e) => setCustomStart(e.target.value)} placeholder="Start (seconds)" aria-label="Clip start in seconds" className="field flex-1" />
              <input type="number" min={0} step="0.5" value={customEnd} onChange={(e) => setCustomEnd(e.target.value)} placeholder="End (seconds)" aria-label="Clip end in seconds" className="field flex-1" />
              <input type="text" value={customTitle} onChange={(e) => setCustomTitle(e.target.value)} placeholder="Title (optional)" aria-label="Clip title" className="field flex-1" />
              <button className="btn-outline justify-center" onClick={addCustomClip}>Add my own clip</button>
            </div>
            <button className="btn-brand mt-4 justify-center" onClick={saveSelection} disabled={busy}>{busy ? 'Saving…' : `Save ${selectedIdx.length} selected clip${selectedIdx.length === 1 ? '' : 's'}`}</button>
            <button className="btn-outline ml-3 mt-4" onClick={() => setShowTranscript(!showTranscript)}>{showTranscript ? 'Hide transcript' : 'Show transcript'}</button>
            {showTranscript && (
              <div className="mt-4 max-h-64 overflow-y-auto rounded-lg border border-[var(--ss-line)] p-3 text-sm text-[var(--ss-muted)]">
                {analysis.segments.map((s, i) => (
                  <p key={i} className="mb-2"><span className="text-brand">{fmtTime(s.start)}</span> {s.text}</p>
                ))}
                {analysis.segments.length === 0 && <p className="text-[var(--ss-faint)]">No speech detected in this video.</p>}
              </div>
            )}
          </div>
        ) : null}
        {analysisMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{analysisMessage}</p>}
        <LimitErrorNotice detail={analysisLimit} />
        {analysisJob && analysisJob.status === 'failed' && (
          <button className="btn-brand mt-4 justify-center" onClick={() => startAnalysis()} disabled={busy}>Try analysis again</button>
        )}
      </div>

      <div className="surface mt-6 p-6">
        <h2 className="section-title">Video ratio</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Pick the frame your clips render in. The default is 9:16 — the vertical Shorts / Reels ratio — and you never have to change it. Wider ratios are unlocked by higher plans.</p>
        <div className="mt-4">
          <RatioPicker value={ratio} onChange={saveRatio} planSlug={project.plan_slug} />
        </div>
        {ratioMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{ratioMessage}</p>}
      </div>

      <div className="surface mt-6 p-6">
        <h2 className="section-title">Storage &amp; retention</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Current: <strong>{retentionLabel(project.retention_days)}</strong>
          {project.expires_at ? <> · auto-deletes on {new Date(project.expires_at).toLocaleDateString()}</> : ' · never auto-deletes'}
          {(() => { const cd = expiryCountdown(project.expires_at); return !cd.permanent && !cd.expired ? (
            <span className={cd.urgency === 'urgent' ? 'font-medium text-red-300' : cd.urgency === 'soon' ? 'font-medium text-amber-300' : ''}> · {cd.label}</span>
          ) : null; })()}
        </p>
        <p className="mt-1 text-xs text-[var(--ss-faint)]">Permanent means no auto-delete — the files stay until you delete the project or your account. The nightly cleanup job only deletes expired, non-permanent files.</p>
        {plan && (
          <div className="mt-4 flex flex-col gap-3 sm:flex-row">
            <select className="field flex-1" value={choice} onChange={(e) => setChoice(e.target.value)} aria-label="Retention period">
              {plan.retention_options.map((o) => (
                <option key={o === null ? 'null' : String(o)} value={o === null ? 'null' : String(o)}>{retentionLabel(o)}</option>
              ))}
            </select>
            <button className="btn-brand justify-center" onClick={saveRetention} disabled={busy}>{busy ? 'Saving…' : 'Save retention'}</button>
          </div>
        )}
        <p className="mt-2 text-xs text-[var(--ss-faint)]">Your plan ({plan?.name ?? project.plan_slug}) allows: {plan ? plan.retention_options.map((o) => retentionLabel(o)).join(', ') : '—'}</p>
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      </div>

      <div className="surface mt-4 p-6">
        <h2 className="section-title">Subtitles &amp; captions</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Pick a caption language — every language is supported, including regional languages. Captions burn into the video with a font for that language&apos;s script; if no font covers the language yet, the clip renders without burned-in captions and the transcript is still available to download.</p>
        <div className="mt-4">
          <CaptionLanguageSelector value={captionLang} onChange={setCaptionLang} />
          <div className="mt-2">
            <CaptionFontStatus code={captionLang} />
          </div>
        </div>
        <label className="field-label mt-4" htmlFor="caption-text">Caption text</label>
        <textarea id="caption-text" className="field min-h-24" value={captionText} onChange={(e) => setCaptionText(e.target.value)} placeholder="Type or paste the caption text for this clip…" />
        <button className="btn-brand mt-3 justify-center" onClick={saveCaption} disabled={busy}>{busy ? 'Saving…' : 'Save caption track'}</button>
        {captionMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{captionMessage}</p>}
      </div>

      <div className="surface mt-4 p-6">
        <h2 className="section-title">Render clips</h2>
        {!analysis ? (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">Analyse the video and save your clip selection first — rendering starts from the clips you picked above.</p>
        ) : (analysis.selected?.length ?? 0) === 0 ? (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">No clips selected yet — pick highlights above (or add your own clip) and save the selection, then render.</p>
        ) : renderJob && renderJob.status !== 'done' && renderJob.status !== 'failed' ? (
          <div className="mt-4">
            <LiveProgress jobId={renderJob.id} downloadHref={`/dashboard/projects/${project.id}`} />
          </div>
        ) : (
          <div>
            <p className="mt-2 text-sm text-[var(--ss-muted)]">
              {analysis.selected.length} clip{analysis.selected.length === 1 ? '' : 's'} ready — {ratio} ({project.quality ? `${project.quality.output_label} output` : project.plan_slug === 'starter' ? '720p max' : '1080p max'} on your plan), captions in {captionLang}
              {plan?.watermark ? ' · watermark burned in' : ' · no watermark on your plan'}.
            </p>
            {project.quality && (
              <div className="mt-3 rounded-lg border border-[var(--ss-accent)]/40 bg-brand-soft p-3 text-sm text-brand">
                <p>Source: {project.quality.source_label ?? 'detecting…'} · Output: {project.quality.output_label} ({project.quality.output_width}×{project.quality.output_height}) — never upscaled beyond your source.</p>
                <p className="mt-1">{project.quality.effective_minutes_text}.</p>
              </div>
            )}
            <div className="mt-4 max-w-xs">
              <label className="field-label" htmlFor="clip-animation">Clip movement</label>
              <select id="clip-animation" className="field" value={animation} onChange={(e) => setAnimation(e.target.value)}>
                <option value="none">Off — clips play as recorded</option>
                <option value="zoom_in">Slow zoom in</option>
                <option value="zoom_out">Slow zoom out</option>
                <option value="pan_left">Pan left</option>
                <option value="pan_right">Pan right</option>
                <option value="punch_in">Punch in at the start</option>
              </select>
              <p className="mt-1 text-xs text-[var(--ss-faint)]">A gentle camera-style movement over the whole clip. Turn it off any time — off renders exactly as before.</p>
            </div>
            <button
              className="btn-brand mt-4 justify-center disabled:opacity-50"
              onClick={startRender}
              disabled={busy || isSafetyLimitCode(renderLimit?.code)}
              title={isSafetyLimitCode(renderLimit?.code) ? (renderLimit?.message ?? 'A fair-use limit is blocking renders right now.') : undefined}
            >{busy ? 'Starting…' : `Render ${analysis.selected.length} clip${analysis.selected.length === 1 ? '' : 's'}`}</button>
          </div>
        )}
        <LimitErrorNotice detail={renderLimit} />
        {renderMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{renderMessage}</p>}
        {renderJob && renderJob.status === 'failed' && (
          <button className="btn-brand mt-4 justify-center disabled:opacity-50" onClick={startRender} disabled={busy || isSafetyLimitCode(renderLimit?.code)} title={isSafetyLimitCode(renderLimit?.code) ? (renderLimit?.message ?? 'A fair-use limit is blocking renders right now.') : undefined}>Try rendering again</button>
        )}
        {clips.length > 0 && (
          <div className="mt-6 space-y-6">
            {(() => { const cd = expiryCountdown(project.expires_at); return (cd.urgency === 'soon' || cd.urgency === 'urgent') ? (
              <p role="alert" className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">These clips {cd.label.toLowerCase()} — download the ones you want to keep, or extend the retention period above, before they are automatically deleted.</p>
            ) : null; })()}
            {/* Preview player — one big player for the selected clip. */}
            <div>
              <h3 className="text-base font-semibold">Preview your clips</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Tap any clip below to watch it here.</p>
              <div className="mt-3 flex flex-col gap-4 sm:flex-row">
                {previewLoading ? (
                  <div className="flex h-80 w-44 shrink-0 items-center justify-center rounded-lg bg-black text-sm text-[var(--ss-muted)]">Loading preview…</div>
                ) : (
                  <video
                    key={clips[previewIdx]?.id}
                    src={previewUrl || undefined}
                    poster={clips[previewIdx] ? thumbUrls[clips[previewIdx].id] : undefined}
                    controls playsInline preload="metadata"
                    className="h-80 w-44 shrink-0 rounded-lg bg-black object-cover"
                  />
                )}
                <div className="min-w-0 flex-1">
                  <p className="font-medium">{clips[previewIdx]?.title}</p>
                  <p className="mt-1 text-sm text-[var(--ss-muted)]">
                    Clip {previewIdx + 1} of {clips.length} · {clips[previewIdx]?.width}×{clips[previewIdx]?.height} · {clips[previewIdx]?.duration_sec}s · {clips[previewIdx] ? (clips[previewIdx].size_bytes / 1024).toFixed(0) : 0} KB · {clips[previewIdx]?.ratio_label} · captions {clips[previewIdx]?.caption_code}{clips[previewIdx]?.watermark_on ? ' · watermarked' : ''}{clips[previewIdx]?.trimmed ? ` · trimmed (was ${clips[previewIdx].trimmed_from?.start}s–${clips[previewIdx].trimmed_from?.end}s)` : ''}{clips[previewIdx]?.animation && clips[previewIdx].animation !== 'none' ? ` · movement: ${CLIP_ANIMATION_LABELS[clips[previewIdx].animation] ?? clips[previewIdx].animation}` : ''}
                  </p>
                  {clips[previewIdx] && (
                    <div className="mt-1">
                      <CaptionFontStatus status={clips[previewIdx].caption_font_status} note={clips[previewIdx].caption_font_note} fallback={clips[previewIdx].caption_fallback} />
                    </div>
                  )}
                  <div className="mt-3 flex gap-2">
                    <button className="btn-outline" onClick={() => selectPreview(previewIdx - 1)} disabled={previewIdx === 0 || busy}>← Previous</button>
                    <button className="btn-outline" onClick={() => selectPreview(previewIdx + 1)} disabled={previewIdx >= clips.length - 1 || busy}>Next →</button>
                  </div>
                  <p className="mt-3 text-xs text-[var(--ss-faint)]">The preview plays the real rendered file — what you see is exactly what downloads.</p>
                </div>
              </div>
            </div>

            {/* Clip list — tap to preview, arrows to reorder. */}
            <div>
              <h3 className="text-base font-semibold">Clips — tap to preview, arrows to reorder</h3>
              <ul className="mt-3 space-y-2">
                {clips.map((c, i) => (
                  <li key={c.id} className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2 ${i === previewIdx ? 'border-[var(--ss-accent)]/60 bg-brand-soft' : 'border-[var(--ss-line)]'}`}>
                    <input
                      type="checkbox"
                      className="h-4 w-4 shrink-0 accent-[var(--ss-accent)]"
                      checked={combineSelected.includes(c.id)}
                      onChange={() => toggleCombine(c.id)}
                      aria-label={`Select ${c.title} for combining`}
                    />
                    {thumbUrls[c.id] ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img src={thumbUrls[c.id]} alt="" className="h-16 w-9 shrink-0 rounded object-cover" />
                    ) : (
                      <span className="h-16 w-9 shrink-0 rounded bg-[var(--ss-raised)]" aria-hidden />
                    )}
                    <button className="min-w-0 flex-1 text-left" onClick={() => selectPreview(i)}>
                      <span className="block truncate text-sm font-medium">{i + 1}. {c.title}</span>
                      <span className="block text-xs text-[var(--ss-muted)]">{c.start}s–{c.end}s · {c.duration_sec}s · {c.ratio_label}{c.face_found ? ' · Face-centred' : ''}{c.caption_mode ? ` · captions: ${c.caption_mode}` : ''}{c.caption_language_fallback ? ` · captions in ${c.caption_code || 'English'} (detected language ${c.caption_language_fallback} not supported)` : ''}</span>
                      <CaptionFontStatus status={c.caption_font_status} note={c.caption_font_note} fallback={c.caption_fallback} />
                      {viralityOn && (c.virality_score ?? c.score) != null && (
                        <span title="This is an AI estimate and does not guarantee views." className={`mt-1 inline-block cursor-help rounded-lg border px-2 py-0.5 text-xs font-semibold ${viralityBadgeClass(c.virality_score ?? c.score ?? 0)}`}>Virality {(c.virality_score ?? c.score)} · AI estimate</span>
                      )}
                      {c.emotion && (
                        <span title={c.emotion_reason || undefined} className="ml-2 mt-1 inline-block cursor-help rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] px-2 py-0.5 text-xs font-semibold text-[var(--ss-faint)]">{EMOTION_LABELS[c.emotion] ?? 'Big moment'}</span>
                      )}
                    </button>
                    <span className="flex shrink-0 gap-1">
                      <button className="btn-outline !px-2 !py-1" onClick={() => moveClip(i, -1)} disabled={i === 0 || busy} aria-label={`Move ${c.title} up`}>↑</button>
                      <button className="btn-outline !px-2 !py-1" onClick={() => moveClip(i, 1)} disabled={i >= clips.length - 1 || busy} aria-label={`Move ${c.title} down`}>↓</button>
                    </span>
                  </li>
                ))}
              </ul>
            </div>

            {/* Combine clips — join the picked clips into one video. */}
            <div>
              <h3 className="text-base font-semibold">Combine clips into one video</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Tick the boxes on the clips above (at least 2), give the combined video a name, and join them in list order — one MP4 with one subtitle file. Your clips stay exactly as they are.</p>
              <div className="mt-3 flex flex-col gap-3 sm:flex-row">
                <div className="flex-1">
                  <label className="field-label" htmlFor="combine-title">Combined video title (optional)</label>
                  <input id="combine-title" type="text" className="field" placeholder="e.g. Best moments" value={combineTitle} onChange={(e) => setCombineTitle(e.target.value)} />
                </div>
                <div className="flex-1">
                  <label className="field-label" htmlFor="combine-transition">How clips join</label>
                  <select id="combine-transition" className="field" value={combineTransition} onChange={(e) => setCombineTransition(e.target.value)}>
                    <option value="cut">Cut — straight join</option>
                    <option value="crossfade">Fade between clips</option>
                    <option value="dip">Fade to black</option>
                    <option value="slide">Slide</option>
                  </select>
                </div>
                <button className="btn-brand justify-center sm:self-end" onClick={startCombine} disabled={busy || combineSelected.length < 2}>Combine {combineSelected.length} selected clip{combineSelected.length === 1 ? '' : 's'}</button>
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
                    <div key={v.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                      <div className="flex flex-col gap-3 sm:flex-row">
                        <video key={v.id} src={combinedUrls[v.id]} poster={thumbUrls[v.id]} controls preload="metadata" className="h-44 w-28 shrink-0 rounded-lg bg-black object-cover" />
                        <div className="min-w-0 flex-1">
                          <p className="font-medium">{v.title}</p>
                          <p className="mt-1 text-sm text-[var(--ss-muted)]">{v.duration_sec}s · {v.width}×{v.height} · {(v.size_bytes / 1024).toFixed(0)} KB · {v.clip_titles.join(' + ')}{v.transition && v.transition !== 'cut' ? ` · ${{ crossfade: 'Fade between clips', dip: 'Fade to black', slide: 'Slide' }[v.transition] ?? v.transition}` : ''}</p>
                          <div className="mt-3 flex flex-wrap gap-3">
                            <button className="btn-outline" onClick={() => downloadFile(v.video_url, safeName(v.title, 'mp4'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download MP4'}</button>
                            <button className="btn-outline" onClick={() => downloadFile(v.srt_url, safeName(v.title, 'srt'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download SRT'}</button>
                          </div>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Trim editor — re-renders the selected clip from the source. */}
            <div>
              <h3 className="text-base font-semibold">Trim “{clips[previewIdx]?.title}”</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Change the start and end (seconds in the original video) and re-render just this clip — same ratio, captions and watermark. A failed trim leaves the current clip untouched.</p>
              <div className="mt-3 flex flex-col gap-3 sm:flex-row">
                <div className="flex-1">
                  <label className="field-label" htmlFor="trim-start">Start (seconds)</label>
                  <input id="trim-start" type="number" min={0} step={0.1} className="field" value={trimStart} onChange={(e) => setTrimStart(e.target.value)} />
                </div>
                <div className="flex-1">
                  <label className="field-label" htmlFor="trim-end">End (seconds)</label>
                  <input id="trim-end" type="number" min={0} step={0.1} className="field" value={trimEnd} onChange={(e) => setTrimEnd(e.target.value)} />
                </div>
                <button className="btn-brand justify-center sm:self-end" onClick={startTrim} disabled={busy}>Trim &amp; re-render</button>
              </div>
              {trimJob && trimJob.status !== 'done' && trimJob.status !== 'failed' && (
                <div className="mt-4"><LiveProgress jobId={trimJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
              )}
              {trimMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{trimMessage}</p>}
              <LimitErrorNotice detail={trimLimit} />
            </div>

            {/* Clean-up — remove silences and filler words from the selected clip. */}
            {cleanOn && clips.length > 0 && (
            <div>
              <h3 className="text-base font-semibold">Clean up “{clips[previewIdx]?.title}”</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Cut the pauses and the ums out of this clip — the captions are re-timed to match, and the original clip is kept so you can undo. Cleaning never charges processing minutes.</p>
              <div className="mt-3 flex flex-wrap items-center gap-4">
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" className="h-4 w-4 accent-[var(--ss-accent)]" checked={cleanSilence} onChange={(e) => { setCleanSilence(e.target.checked); setCleanPreview(null); }} />
                  Remove silences
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" className="h-4 w-4 accent-[var(--ss-accent)]" checked={cleanFillers} onChange={(e) => { setCleanFillers(e.target.checked); setCleanPreview(null); }} />
                  Remove filler words
                </label>
                <label className="flex items-center gap-2 text-sm">Strength
                  <select aria-label="Clean-up strength" className="field !w-auto" value={cleanStrength} onChange={(e) => { setCleanStrength(e.target.value); setCleanPreview(null); }}>
                    <option value="gentle">Gentle</option>
                    <option value="normal">Normal</option>
                    <option value="strong">Strong</option>
                  </select>
                </label>
                <button className="btn-outline justify-center" onClick={startCleanPreview} disabled={busy || (!cleanSilence && !cleanFillers)}>Preview what will be removed</button>
                <button className="btn-brand justify-center" onClick={startClean} disabled={busy || (!cleanSilence && !cleanFillers)}>Clean &amp; re-render</button>
                {clips[previewIdx]?.cleaned && (
                  <button className="btn-outline justify-center" onClick={undoClean} disabled={busy}>Undo — use original</button>
                )}
              </div>
              {clips[previewIdx]?.cleaned && (
                <p className="mt-2 text-xs text-[var(--ss-muted)]">This is the cleaned copy — {clips[previewIdx]?.clean?.seconds_removed ?? '?'}s removed from the original. Undo deletes this copy and brings the original back.</p>
              )}
              {cleanPreview && (
                <div className="mt-3 rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                  <p><strong>{cleanPreview.removed_seconds.toFixed(1)}s</strong> would be removed ({cleanPreview.silence_seconds.toFixed(1)}s of silence, {cleanPreview.filler_seconds.toFixed(1)}s of filler words) — {cleanPreview.original_seconds.toFixed(1)}s → {cleanPreview.cleaned_seconds.toFixed(1)}s.</p>
                  {cleanPreview.filler_beta && <p className="mt-1 text-xs text-amber-300">Filler-word removal is Beta for this language — the list is empty, so no filler words will be removed yet.</p>}
                  {cleanPreview.capped && <p className="mt-1 text-xs text-amber-300">No more than 35% of a clip is ever removed — {cleanPreview.skipped_seconds.toFixed(1)}s of removable audio stays in.</p>}
                  {cleanPreview.warnings.map((w, i) => (<p key={i} className="mt-1 text-xs text-amber-300">{w}</p>))}
                </div>
              )}
              {cleanJob && cleanJob.status !== 'done' && cleanJob.status !== 'failed' && (
                <div className="mt-4"><LiveProgress jobId={cleanJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
              )}
              {cleanMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{cleanMessage}</p>}
              <LimitErrorNotice detail={cleanLimit} />
            </div>
            )}

            {/* Enhance speech — clearer speech for the selected clip. */}
            {enhanceOn && clips.length > 0 && (
            <div>
              <h3 className="text-base font-semibold">Enhance speech — “{clips[previewIdx]?.title}”</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Make the voice clearer — background noise down, loudness evened out. The video is untouched and the captions stay exactly as they are. The enhanced clip is a new copy, and the original is kept so you can undo. Enhancement never charges processing minutes.</p>
              <div className="mt-3 flex flex-wrap items-center gap-4">
                <button className="btn-outline justify-center" onClick={startEnhancePreview} disabled={busy}>Check the audio</button>
                <button className="btn-brand justify-center" onClick={startEnhance} disabled={busy}>Enhance speech</button>
                {clips[previewIdx]?.enhanced && (
                  <button className="btn-outline justify-center" onClick={undoEnhance} disabled={busy}>Undo — use original</button>
                )}
              </div>
              {clips[previewIdx]?.enhanced && clips[previewIdx]?.enhancement && (
                <p className="mt-2 text-xs text-[var(--ss-muted)]">This is the enhanced copy — background noise {clips[previewIdx]?.enhancement?.noise_before_dbfs?.toFixed(1) ?? '?'} → {clips[previewIdx]?.enhancement?.noise_after_dbfs?.toFixed(1) ?? '?'} dBFS, loudness {clips[previewIdx]?.enhancement?.loudness_before_lufs?.toFixed(1) ?? '?'} → {clips[previewIdx]?.enhancement?.loudness_after_lufs?.toFixed(1) ?? '?'} LUFS. Undo deletes this copy and brings the original back.</p>
              )}
              {enhancePreview && (
                <div className="mt-3 rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                  {enhancePreview.nothing_to_do ? (
                    <p>{enhancePreview.message}</p>
                  ) : (
                    <p>{enhancePreview.message} Background noise is {enhancePreview.noise_dbfs.toFixed(1)} dBFS, loudness is {enhancePreview.loudness_lufs.toFixed(1)} LUFS.</p>
                  )}
                  {enhancePreview.warnings.map((w, i) => (<p key={i} className="mt-1 text-xs text-amber-300">{w}</p>))}
                </div>
              )}
              {enhanceJob && enhanceJob.status !== 'done' && enhanceJob.status !== 'failed' && (
                <div className="mt-4"><LiveProgress jobId={enhanceJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
              )}
              {enhanceMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{enhanceMessage}</p>}
              <LimitErrorNotice detail={enhanceLimit} />
            </div>
            )}

            {/* Caption editor — style, live preview, edit lines, restyle. */}
            {wordCaptionsOn && clips.length > 0 && (
            <div>
              <h3 className="text-base font-semibold">Captions — “{clips[previewIdx]?.title}”</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Animated word-highlight captions: the word being spoken lights up in the highlight colour while the rest of the line stays in the text colour. Edit the words and timing below, change the style, and re-render just this clip — the transcript is never re-run.</p>
              {clips[previewIdx] && (
                <div className="mt-1">
                  <CaptionFontStatus status={clips[previewIdx].caption_font_status} note={clips[previewIdx].caption_font_note} fallback={clips[previewIdx].caption_fallback} />
                </div>
              )}
              {!captionEditorOpen ? (
                <button className="btn-outline mt-3 justify-center" onClick={openCaptionEditor} disabled={busy}>Edit captions &amp; style</button>
              ) : (
                <div className="mt-3 space-y-4">
                  {captionMode === 'sentence' && (
                    <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
                      Word-by-word highlighting is off for this clip — {captionFallback || 'the word timestamps were not good enough'} — so it uses sentence captions instead.
                    </p>
                  )}
                  {captionStyle && (
                    <div className="rounded-lg border border-[var(--ss-line)] p-4">
                      <p className="text-sm font-medium">Style</p>
                      <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3">
                        <div>
                          <label className="field-label" htmlFor="cap-words">Words per line</label>
                          <input id="cap-words" type="number" min={1} max={10} className="field" value={captionStyle.max_words_per_line} onChange={(e) => setCaptionStyle({ ...captionStyle, max_words_per_line: Number(e.target.value) || 4 })} />
                        </div>
                        <div>
                          <label className="field-label" htmlFor="cap-size">Font size</label>
                          <input id="cap-size" type="number" min={20} max={120} className="field" value={captionStyle.font_size} onChange={(e) => setCaptionStyle({ ...captionStyle, font_size: Number(e.target.value) || 54 })} />
                        </div>
                        <div>
                          <label className="field-label" htmlFor="cap-animation">Animation</label>
                          <select id="cap-animation" className="field" value={captionStyle.animation} onChange={(e) => setCaptionStyle({ ...captionStyle, animation: e.target.value as CaptionStyle['animation'] })}>
                            <option value="word_highlight">Word highlight</option>
                            <option value="fade_in">Fade in</option>
                            <option value="none">None (sentence captions)</option>
                          </select>
                        </div>
                        <div>
                          <label className="field-label" htmlFor="cap-text">Text colour</label>
                          <input id="cap-text" type="color" className="field h-10" value={captionStyle.text_color} onChange={(e) => setCaptionStyle({ ...captionStyle, text_color: e.target.value })} />
                        </div>
                        <div>
                          <label className="field-label" htmlFor="cap-hl">Highlight colour</label>
                          <input id="cap-hl" type="color" className="field h-10" value={captionStyle.highlight_color} onChange={(e) => setCaptionStyle({ ...captionStyle, highlight_color: e.target.value })} />
                        </div>
                        <div>
                          <label className="field-label" htmlFor="cap-position">Position</label>
                          <select id="cap-position" className="field" value={captionStyle.position} onChange={(e) => setCaptionStyle({ ...captionStyle, position: e.target.value as CaptionStyle['position'] })}>
                            <option value="bottom">Lower middle (safe area)</option>
                            <option value="top">Top</option>
                          </select>
                        </div>
                        <div>
                          <label className="field-label" htmlFor="cap-outline">Outline</label>
                          <input id="cap-outline" type="number" min={0} max={5} className="field" value={captionStyle.outline} onChange={(e) => setCaptionStyle({ ...captionStyle, outline: Number(e.target.value) || 0 })} />
                        </div>
                        <div>
                          <label className="field-label" htmlFor="cap-shadow">Shadow</label>
                          <input id="cap-shadow" type="number" min={0} max={5} className="field" value={captionStyle.shadow} onChange={(e) => setCaptionStyle({ ...captionStyle, shadow: Number(e.target.value) || 0 })} />
                        </div>
                        <div className="flex items-end gap-2 pb-1">
                          <input id="cap-box" type="checkbox" className="h-4 w-4 accent-[var(--ss-accent)]" checked={captionStyle.background_box} onChange={(e) => setCaptionStyle({ ...captionStyle, background_box: e.target.checked })} />
                          <label htmlFor="cap-box" className="text-sm">Background box</label>
                        </div>
                      </div>
                      {/* Caption font — the renderer burns captions in with
                          the caption language's font (no per-clip font
                          slot). Admins change the language default here;
                          everyone else previews only. */}
                      <div className="mt-3">
                        <CaptionFontPicker
                          code={captionLang}
                          currentFontFile={captionLangFontFile}
                          mode={isAdmin ? 'admin' : 'preview'}
                          onPreviewFont={setPreviewFont}
                          onFontChanged={(updated) => setCaptionLangFontFile(updated.font_file)}
                        />
                      </div>
                      {/* Live preview of the style. */}
                      <div className="mt-4 overflow-hidden rounded-lg bg-black">
                        <div className={`flex min-h-24 items-${captionStyle.position === 'top' ? 'start' : 'end'} justify-center p-4`}>
                          <p className="text-center text-lg font-bold leading-snug" style={{
                            fontFamily: previewFont ? `'${captionPreviewFontFamily(previewFont.file)}', sans-serif` : undefined,
                            color: captionStyle.text_color,
                            textShadow: `${captionStyle.outline}px ${captionStyle.outline}px 0 #000, ${captionStyle.shadow}px ${captionStyle.shadow}px 2px rgba(0,0,0,0.8)`,
                            background: captionStyle.background_box ? 'rgba(0,0,0,0.55)' : 'transparent',
                            padding: captionStyle.background_box ? '2px 8px' : 0,
                            borderRadius: 6,
                          }}>
                            The quick brown <span style={{ color: captionStyle.highlight_color }}>fox</span> jumps
                          </p>
                        </div>
                        <p className="border-t border-white/10 px-3 py-1 text-center text-[11px] text-white/60">Live preview — the highlighted word is the one being spoken</p>
                      </div>
                    </div>
                  )}
                  <div>
                    <p className="text-sm font-medium">Caption lines — edit text and timing, split or merge</p>
                    {captionLines.length === 0 && <p className="mt-2 text-sm text-[var(--ss-muted)]">No caption lines yet.</p>}
                    <div className="mt-2 space-y-2">
                      {captionLines.map((line, i) => (
                        <div key={i} className="rounded-lg border border-[var(--ss-line)] p-3">
                          <div className="flex flex-col gap-2 sm:flex-row">
                            <input type="number" min={0} step={0.1} className="field w-24" value={line.start} aria-label={`Line ${i + 1} start seconds`} onChange={(e) => setCaptionLines((prev) => prev.map((ln, j) => j === i ? { ...ln, start: Number(e.target.value) || 0 } : ln))} />
                            <input type="number" min={0} step={0.1} className="field w-24" value={line.end} aria-label={`Line ${i + 1} end seconds`} onChange={(e) => setCaptionLines((prev) => prev.map((ln, j) => j === i ? { ...ln, end: Number(e.target.value) || 0 } : ln))} />
                            <input type="text" className="field flex-1" value={line.text} aria-label={`Line ${i + 1} text`} onChange={(e) => setCaptionLines((prev) => prev.map((ln, j) => j === i ? { ...ln, text: e.target.value } : ln))} />
                          </div>
                          <div className="mt-2 flex gap-2">
                            <button className="btn-outline !px-2 !py-1 text-xs" onClick={() => splitCaptionLine(i)} disabled={busy}>Split line</button>
                            <button className="btn-outline !px-2 !py-1 text-xs" onClick={() => mergeCaptionLine(i)} disabled={busy || i >= captionLines.length - 1}>Merge with next</button>
                          </div>
                        </div>
                      ))}
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <button className="btn-outline justify-center" onClick={saveCaptionEdits} disabled={busy}>Save caption edits</button>
                      <button className="btn-brand justify-center" onClick={startRestyle} disabled={busy || !captionStyle}>Save &amp; re-render with this style</button>
                      <button className="btn-outline justify-center" onClick={() => setCaptionEditorOpen(false)}>Close editor</button>
                    </div>
                    {captionLinesMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{captionLinesMessage}</p>}
                    {restyleJob && restyleJob.status !== 'done' && restyleJob.status !== 'failed' && (
                      <div className="mt-4"><LiveProgress jobId={restyleJob.id} downloadHref={`/dashboard/projects/${project.id}`} /></div>
                    )}
                    {restyleMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{restyleMessage}</p>}
                    <LimitErrorNotice detail={restyleLimit} />
                  </div>
                </div>
              )}
            </div>
            )}

            {/* Smart reframe (Phase 4) — face tracking / manual crop /
                two-person / fit-blur for the selected clip. Centre crop
                stays the default; nothing changes unless the user saves
                a framing and re-renders. */}
            <div>
              <ReframeEditor
                clip={clips[previewIdx]}
                sourceWidth={project.width}
                sourceHeight={project.height}
                plan={plan}
                onReframed={async () => { const c = await fetchClips(id); setClips(c); }}
              />
            </div>

            {/* Caption translation (Phase 5) — translate the selected
                clip's captions into Hindi or Telugu. Nothing translates
                without the user picking a language and pressing the
                button; each translation is a separate track with its
                own SRT download and an "AI translation" label. */}
            <div>
              <TranslationEditor
                clip={clips[previewIdx]}
                plan={plan}
                flags={flags}
                onTranslated={async () => { const c = await fetchClips(id); setClips(c); }}
              />
            </div>

            {/* Stock B-roll (Phase 5) — cover short moments of the
                selected clip with stock video. OFF by default per clip:
                nothing is suggested or overlaid until the user turns it
                on, picks an option per moment, and re-renders. */}
            <div>
              <BrollEditor
                clip={clips[previewIdx]}
                plan={plan}
                flags={flags}
                onBrollRendered={async () => { const c = await fetchClips(id); setClips(c); }}
              />
            </div>

            {/* Media library — free music, sound effects and motion
                graphics for the selected clip. Adding only saves to
                the list; Apply renders a NEW clip and the original
                stays in the list (Undo deletes the new copy). */}
            {mediaLibraryOn && clips[previewIdx]?.status === 'done' && (
              <div>
                <MediaLibraryBox
                  scope="clip"
                  scopeId={clips[previewIdx].id}
                  durationSec={clips[previewIdx].duration_sec}
                  title={clips[previewIdx].title}
                  flags={flags}
                  onApplied={async () => { const c = await fetchClips(id); setClips(c); }}
                />
              </div>
            )}

            {/* Brand kit (Phase 6) — apply a saved template or preset
                to the selected clip. Sets the caption style + colours
                in the caption editor above; the logo, intro and outro
                are applied by the server when the clip renders. */}
            <div>
              <BrandKitClipApply onApply={applyBrandTemplate} />
            </div>

            {/* Download centre — everything, or one clip at a time. */}
            <div>
              <h3 className="text-base font-semibold">Download centre</h3>
              <div className="mt-3 flex flex-wrap gap-3">
                <button className="btn-brand" onClick={() => downloadFile(`/api/projects/${project.id}/download-all`, 'shortsage-clips.zip')} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download all clips (ZIP)'}</button>
                <button className="btn-outline" onClick={() => downloadFile(`/api/projects/${project.id}/export-xml`, safeName(project.name || 'shortsage-project', 'fcpxml'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Export XML'}</button>
              </div>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">The ZIP holds every rendered clip (MP4 + SRT each) and the timeline XML, in the order above. Or download one clip:</p>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">The XML opens the clips as a timeline in Final Cut Pro, DaVinci Resolve or Premiere Pro — open it from the same folder as the clip files.</p>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">Publishing uploads only the clip you choose, to the account you connected, when you press the button — ShortSage never posts anything on your behalf without that press. YouTube uploads are private by default; TikTok uploads are Only me by default.</p>
              {publishMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{publishMessage}</p>}
              <div className="mt-3 space-y-2">
                {clips.map((c) => (
                  <div key={c.id} className="rounded-lg border border-[var(--ss-line)] px-3 py-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="flex items-center gap-2 text-sm">
                        {thumbUrls[c.id] ? (
                          // eslint-disable-next-line @next/next/no-img-element
                          <img src={thumbUrls[c.id]} alt="" className="h-16 w-9 shrink-0 rounded object-cover" />
                        ) : (
                          <span className="h-16 w-9 shrink-0 rounded bg-[var(--ss-raised)]" aria-hidden />
                        )}
                        {c.title} · {(c.size_bytes / 1024).toFixed(0)} KB
                      </span>
                      <span className="flex gap-3">
                        <button className="btn-outline" onClick={() => downloadFile(c.video_url, safeName(c.title, 'mp4'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download MP4'}</button>
                        <button className="btn-outline" onClick={() => downloadFile(c.srt_url, safeName(c.title, 'srt'))} disabled={downloading !== null}>{downloading ? 'Downloading…' : 'Download SRT'}</button>
                        {canAutoPost && (
                          <button className="btn-outline" onClick={() => openPublishForm(c, 'youtube')} disabled={publishingId === c.id || busy}>Publish to YouTube</button>
                        )}
                        {canIgPost && (
                          <button className="btn-outline" onClick={() => openPublishForm(c, 'instagram')} disabled={publishingId === c.id || busy}>Publish to Instagram</button>
                        )}
                        {canFbPost && (
                          <button className="btn-outline" onClick={() => openPublishForm(c, 'facebook')} disabled={publishingId === c.id || busy}>Publish to Facebook</button>
                        )}
                        {canTtPost && (
                          <button className="btn-outline" onClick={() => openPublishForm(c, 'tiktok')} disabled={publishingId === c.id || busy}>Publish to TikTok</button>
                        )}
                      </span>
                    </div>
                    {publishForm && publishForm.clipId === c.id && (
                      <div className="mt-3 space-y-2 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] p-3">
                        {/* Platform tabs — switch without closing the form. */}
                        <div className="flex flex-wrap gap-2" role="tablist" aria-label="Publish platform">
                          {([
                            ['youtube', 'YouTube', canAutoPost],
                            ['instagram', 'Instagram', canIgPost],
                            ['facebook', 'Facebook', canFbPost],
                            ['tiktok', 'TikTok', canTtPost],
                          ] as const).map(([p, label, allowed]) => allowed && (
                            <button key={p} role="tab" aria-selected={publishForm.platform === p}
                              className={publishForm.platform === p ? 'btn-brand !px-3 !py-1 text-xs' : 'btn-outline !px-3 !py-1 text-xs'}
                              onClick={() => openPublishForm(c, p)}>{label}</button>
                          ))}
                        </div>
                        {publishForm.platform === 'youtube' ? (
                          <>
                            <p className="text-xs text-[var(--ss-muted)]">Account: {ytAccount || 'No YouTube account connected — connect it in Settings first.'}</p>
                            <label className="block text-xs text-[var(--ss-muted)]">Video title
                              <input aria-label="YouTube video title" className="field mt-1" value={ytTitle} maxLength={100} onChange={(e) => setYtTitle(e.target.value)} />
                            </label>
                            <label className="block text-xs text-[var(--ss-muted)]">Description
                              <input aria-label="YouTube video description" className="field mt-1" value={ytDescription} maxLength={5000} onChange={(e) => setYtDescription(e.target.value)} />
                            </label>
                            <label className="block text-xs text-[var(--ss-muted)]">Hashtags (comma-separated)
                              <input aria-label="YouTube hashtags" className="field mt-1" value={ytTags} placeholder="#shorts, #telugu" onChange={(e) => setYtTags(e.target.value)} />
                            </label>
                            <label className="block text-xs text-[var(--ss-muted)]">Who can see it on YouTube
                              <select aria-label="YouTube visibility" className="field mt-1" value={ytPrivacy} onChange={(e) => setYtPrivacy(e.target.value)}>
                                <option value="private">Private (only you)</option>
                                <option value="unlisted">Unlisted (anyone with the link)</option>
                                <option value="public">Public</option>
                              </select>
                            </label>
                            {ytAuditStatus === 'pending' && <p className="text-xs text-amber-300">Your video may be uploaded as private because ShortSage is awaiting YouTube approval — even if you pick Public, YouTube may keep it private until the app is approved.</p>}
                            {ytJob && (
                              <div className="rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                                <p>Status: <strong>{ytJob.status}</strong>{ytJob.status === 'published' && ytJob.platform_url ? <> — <a className="underline" href={ytJob.platform_url} target="_blank" rel="noreferrer">Watch on YouTube</a></> : null}{ytJob.status === 'failed' && ytJob.error_message ? ` — ${ytJob.error_message}` : ''}</p>
                                {ytJob.status === 'failed' && <button className="btn-outline mt-2 !px-2 !py-1 text-xs" onClick={() => retryYtJob(ytJob)} disabled={publishingId === ytJob.clip_id}>Retry upload</button>}
                                {ytJob.deferred_reason === 'quota' && ytJob.next_attempt_at && <p className="mt-1 text-xs text-amber-300">Will upload after quota resets at {new Date(ytJob.next_attempt_at).toLocaleString()}.</p>}
                              </div>
                            )}
                            {ytJobs.length > 0 && !ytJob && (
                              <p className="text-xs text-[var(--ss-muted)]">Previous uploads for this clip: {ytJobs.map((j) => `${j.status}${j.platform_url ? ` (${j.platform_url})` : ''}`).join(', ')}</p>
                            )}
                          </>
                        ) : publishForm.platform === 'instagram' ? (
                          <>
                            <p className="text-xs text-[var(--ss-muted)]">Account: {igConnName || 'No Instagram account connected — connect your Instagram professional account in Settings first (it needs a Facebook Page linked to it).'}</p>
                            <label className="block text-xs text-[var(--ss-muted)]">Reel caption
                              <input aria-label="Instagram reel caption" className="field mt-1" value={pubCaption} maxLength={2200} onChange={(e) => setPubCaption(e.target.value)} />
                            </label>
                            <label className="block text-xs text-[var(--ss-muted)]">Hashtags (comma-separated)
                              <input aria-label="Instagram hashtags" className="field mt-1" value={pubTags} placeholder="#shorts, #telugu" onChange={(e) => setPubTags(e.target.value)} />
                            </label>
                            {igReviewStatus === 'pending' && <p className="text-xs text-amber-300">ShortSage's Meta app is still in review — only accounts of people with a role on the app can connect for now.</p>}
                            <p className="text-xs text-[var(--ss-faint)]">Reels post publicly to your professional account. Instagram needs a Business or Creator account linked to a Facebook Page.</p>
                          </>
                        ) : publishForm.platform === 'tiktok' ? (
                          <>
                            {ttCreator && <p className="text-xs text-[var(--ss-muted)]">Posting as: <strong>{ttCreator.creator_nickname || ttCreator.creator_username || 'your TikTok account'}</strong></p>}
                            <label className="block text-xs text-[var(--ss-muted)]">Who can see it on TikTok
                              <select aria-label="TikTok privacy" className="field mt-1" value={ttPrivacy} onChange={(e) => setTtPrivacy(e.target.value)} disabled={!ttConnected}>
                                {(ttCreator?.privacy_level_options ?? ['SELF_ONLY', 'PUBLIC_TO_EVERYONE', 'MUTUAL_FOLLOW_FRIENDS', 'FOLLOWER_OF_CREATOR']).map((o) => (
                                  <option key={o} value={o}>{o === 'SELF_ONLY' ? 'Only me' : o === 'PUBLIC_TO_EVERYONE' ? 'Everyone' : o === 'MUTUAL_FOLLOW_FRIENDS' ? 'Mutual follow friends' : 'Followers'}</option>
                                ))}
                              </select>
                            </label>
                            <label className="block text-xs text-[var(--ss-muted)]">Video title
                              <input aria-label="TikTok video title" className="field mt-1" value={ttTitle} maxLength={2200} onChange={(e) => setTtTitle(e.target.value)} disabled={!ttConnected} />
                            </label>
                            <label className="flex items-start gap-2 text-xs text-[var(--ss-muted)]">
                              <input type="checkbox" className="mt-0.5" checked={ttCommercial} onChange={(e) => setTtCommercial(e.target.checked)} disabled={!ttConnected} />
                              <span>This video is commercial content (brand partnership or promoting my own brand). TikTok requires this disclosure before posting.</span>
                            </label>
                            <label className="flex items-start gap-2 text-xs text-[var(--ss-muted)]">
                              <input type="checkbox" className="mt-0.5" checked={ttMusicConsent} onChange={(e) => setTtMusicConsent(e.target.checked)} disabled={!ttConnected} />
                              <span>I agree to TikTok's music usage terms for this post.</span>
                            </label>
                            <label className="flex items-start gap-2 text-xs text-[var(--ss-muted)]">
                              <input type="checkbox" className="mt-0.5" checked={ttIsAigc} onChange={(e) => setTtIsAigc(e.target.checked)} disabled={!ttConnected} />
                              <span>This video was made with AI (labels it as AI-generated on TikTok).</span>
                            </label>
                            {ttAuditStatus === 'pending' && <p className="text-xs text-amber-300">Your video will be uploaded as private because ShortSage is awaiting TikTok approval — even if you pick Everyone, TikTok keeps it private until the app passes its audit.</p>}
                            {!ttConnected && <p className="text-xs text-amber-300">No TikTok account is connected — connect your TikTok account in Settings first.</p>}
                          </>
                        ) : (
                          <>
                            <label className="block text-xs text-[var(--ss-muted)]">Post to (your Facebook Page)
                              <select aria-label="Facebook Page" className="field mt-1" value={fbPageId} onChange={(e) => setFbPageId(e.target.value)} disabled={!fbConnected}>
                                {fbPages.map((p) => (
                                  <option key={p.id} value={p.id}>Page: {p.name}</option>
                                ))}
                              </select>
                            </label>
                            <label className="block text-xs text-[var(--ss-muted)]">Reel caption
                              <input aria-label="Facebook reel caption" className="field mt-1" value={pubCaption} maxLength={5000} onChange={(e) => setPubCaption(e.target.value)} />
                            </label>
                            <label className="block text-xs text-[var(--ss-muted)]">Hashtags (comma-separated)
                              <input aria-label="Facebook hashtags" className="field mt-1" value={pubTags} placeholder="#shorts, #telugu" onChange={(e) => setPubTags(e.target.value)} />
                            </label>
                            {fbReviewStatus === 'pending' && <p className="text-xs text-amber-300">ShortSage's Meta app is still in review — only accounts of people with a role on the app can connect for now.</p>}
                            <p className="text-xs text-[var(--ss-faint)]">Reels post publicly to the Page you pick. Facebook Reels can only go to a Page, never to a personal profile.</p>
                            {!fbConnected && <p className="text-xs text-amber-300">No Facebook account is connected — connect your Facebook account and pick a Page in Settings first.</p>}
                          </>
                        )}
                        {/* Scheduler — post now, or at a time you pick. */}
                        {schedOn && (
                          <div className="rounded-lg border border-[var(--ss-line)] p-3">
                            <div className="flex flex-wrap gap-4 text-xs">
                              <label className="flex items-center gap-1.5">
                                <input type="radio" name="sched-mode" checked={schedMode === 'now'} onChange={() => setSchedMode('now')} /> Post now
                              </label>
                              <label className="flex items-center gap-1.5">
                                <input type="radio" name="sched-mode" checked={schedMode === 'schedule'} onChange={() => setSchedMode('schedule')} disabled={schedPlanOk === false} /> Schedule for later
                              </label>
                            </div>
                            {schedMode === 'schedule' && (
                              <>
                                <label className="mt-2 block text-xs text-[var(--ss-muted)]">Date and time
                                  <input aria-label="Scheduled date and time" type="datetime-local" className="field mt-1" value={schedDateTime} onChange={(e) => setSchedDateTime(e.target.value)} />
                                </label>
                                <p className="mt-1 text-xs text-[var(--ss-faint)]">Times are in {schedTimezone}. The post goes out at that time, even if you are offline. {schedMax !== null && `You have ${schedCount} of ${schedMax} scheduled posts.`}</p>
                                {schedPlanOk === false && <p className="mt-1 text-xs text-amber-300">Scheduling is not included in your plan — upgrade to Creator or Studio Pro to schedule posts.</p>}
                              </>
                            )}
                          </div>
                        )}
                        {publishForm.platform !== 'youtube' && pubJob && (
                          <div className="rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                            <p>Status: <strong>{pubJob.status}</strong>{pubJob.status === 'published' && pubJob.platform_url ? <> — <a className="underline" href={pubJob.platform_url} target="_blank" rel="noreferrer">View the post</a></> : null}{pubJob.status === 'failed' && pubJob.error_message ? ` — ${pubJob.error_message}` : ''}{pubJob.status === 'scheduled' && pubJob.scheduled_for ? ` — goes out ${new Date(pubJob.scheduled_for).toLocaleString()}` : ''}{pubJob.forced_private ? ' — uploaded as private because the app is awaiting approval.' : ''}</p>
                            {pubJob.status === 'failed' && <button className="btn-outline mt-2 !px-2 !py-1 text-xs" onClick={() => retryPubJob(pubJob)} disabled={publishingId === pubJob.clip_id}>Retry upload</button>}
                            {pubJob.status === 'scheduled' && <button className="btn-outline mt-2 !px-2 !py-1 text-xs" onClick={() => cancelPubJob(pubJob)} disabled={publishingId === pubJob.clip_id}>Cancel scheduled post</button>}
                            {pubJob.deferred_reason === 'quota' && pubJob.next_attempt_at && <p className="mt-1 text-xs text-amber-300">Will upload after the daily limit resets at {new Date(pubJob.next_attempt_at).toLocaleString()}.</p>}
                          </div>
                        )}
                        {publishForm.platform !== 'youtube' && pubJobs.length > 0 && !pubJob && (
                          <p className="text-xs text-[var(--ss-muted)]">Previous posts for this clip: {pubJobs.map((j) => `${j.status}${j.platform_url ? ` (${j.platform_url})` : ''}`).join(', ')}</p>
                        )}
                        <div className="flex gap-3">
                          <button className="btn-brand" onClick={() => submitPublishForm(c)} disabled={publishingId === c.id || busy || (publishForm.platform === 'youtube' && (!ytAccount || ytPlanOk === false)) || (publishForm.platform === 'instagram' && !igConnName) || (publishForm.platform === 'facebook' && !fbConnected) || (publishForm.platform === 'tiktok' && !ttConnected)}>{publishingId === c.id ? 'Posting…' : schedMode === 'schedule' ? 'Schedule post' : publishForm.platform === 'youtube' ? 'Publish to YouTube' : publishForm.platform === 'tiktok' ? 'Post to TikTok' : `Post Reel to ${publishForm.platform === 'instagram' ? 'Instagram' : 'Facebook'}`}</button>
                          <button className="btn-outline" onClick={() => setPublishForm(null)}>Cancel</button>
                        </div>
                        {publishForm.platform === 'youtube' ? (
                          <p className="text-xs text-[var(--ss-faint)]">By pressing Publish, you agree that ShortSage will upload only this clip to the YouTube account above, using the connection you granted. We never post anything else. The upload runs in the background — this page shows its status, and nothing is marked published until YouTube confirms it.</p>
                        ) : publishForm.platform === 'tiktok' ? (
                          <p className="text-xs text-[var(--ss-faint)]">By pressing Post, you agree that ShortSage will upload only this clip to the connected TikTok account, using the connection you granted. We never post anything else. Only me means only you can see it on TikTok. Note: until TikTok approves (audits) the ShortSage app, TikTok keeps API posts visible only to the account owner, even if you pick Everyone.</p>
                        ) : (
                          <p className="text-xs text-[var(--ss-faint)]">By pressing Post, you agree that ShortSage will upload only this clip to the {publishForm.platform === 'instagram' ? 'Instagram' : 'Facebook'} account above, using the connection you granted. We never post anything else. Posting is public — the Reel goes live as soon as you press Post. Scheduling posts it at the time you picked, even if you are offline.</p>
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

      <div className="surface mt-4 p-6">
        <h2 className="section-title">Delete this project</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">You can delete anytime. Deleting removes the source video, generated clips and transcripts immediately. This cannot be undone.</p>
        {!confirmDelete ? (
          <button className="btn-outline mt-4 !border-red-500/50 !text-red-300" onClick={() => setConfirmDelete(true)} disabled={busy}>Delete project…</button>
        ) : (
          <div className="mt-4 flex gap-3">
            <button className="rounded-xl bg-[var(--ss-bad)] px-4 py-2 text-sm font-semibold text-[#fff]" onClick={remove} disabled={busy}>{busy ? 'Deleting…' : 'Yes, delete it'}</button>
            <button className="btn-outline" onClick={() => setConfirmDelete(false)}>Cancel</button>
          </div>
        )}
      </div>
    </div>
  );
}

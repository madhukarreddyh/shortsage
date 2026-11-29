'use client';
import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import LiveProgress from './LiveProgress';
import {
  fetchCaptionLanguages, fetchJobProgress, fetchMediaBlob, fetchTranslations,
  renderTranslation, saveTranslationLines, translateClip, translationSrtUrl,
  type CaptionLanguage, type JobProgress, type Plan, type RenderedClip, type TranslationRecord,
} from '@/lib/api';

/** Caption translation — the clip editor's translation section (Phase 5).
 *
 *  Studio Pro and above only (plans.translation_enabled) — the server
 *  enforces it (422 naming Studio Pro); this UI only locks the
 *  controls. Nothing translates without an explicit user choice: the
 *  user picks a target language and presses "Translate captions".
 *  Translated captions burn in as sentence captions (translations
 *  carry no word timestamps) and every translated track carries the
 *  label "AI translation. Please review before publishing."
 *  A stored translation for the same transcript is reused without
 *  another AI call (the server answers cached=True).
 */
export default function TranslationEditor({
  clip, plan, flags, onTranslated,
}: {
  clip: RenderedClip;
  plan: Plan | null;
  flags?: { translation?: boolean } | null;
  onTranslated?: () => Promise<void> | void;
}) {
  const [languages, setLanguages] = useState<CaptionLanguage[]>([]);
  const [translations, setTranslations] = useState<TranslationRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [target, setTarget] = useState('');
  const [translateJob, setTranslateJob] = useState<JobProgress | null>(null);
  const [renderJob, setRenderJob] = useState<JobProgress | null>(null);
  const [renderingLang, setRenderingLang] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [editLines, setEditLines] = useState<Record<string, { start: number; end: number; text: string }[]>>({});
  const [editDirty, setEditDirty] = useState<Record<string, boolean>>({});
  const [savingLang, setSavingLang] = useState('');
  const [renderNotified, setRenderNotified] = useState(false);

  const canTranslate = plan?.translation_enabled ?? false;
  const flagOn = flags?.translation !== false;
  const sourceCode = (clip.caption_code || 'en').toLowerCase();
  const sourceLang = languages.find((l) => l.code.toLowerCase() === sourceCode);
  const targets = languages.filter(
    (l) => l.is_active && l.supports_translation && l.code.toLowerCase() !== sourceCode,
  );

  const loadAll = useCallback(async () => {
    setLoading(true); setLoadError('');
    try {
      const [langs, trs] = await Promise.all([fetchCaptionLanguages(), fetchTranslations(clip.id)]);
      setLanguages(langs);
      setTranslations(trs);
      const next: Record<string, { start: number; end: number; text: string }[]> = {};
      for (const t of trs) {
        next[t.language] = t.segments.map((s) => ({ start: s.start, end: s.end, text: s.text }));
      }
      setEditLines(next);
      setEditDirty({});
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : 'Could not load the translations.');
    }
    setLoading(false);
  }, [clip.id]);

  useEffect(() => { loadAll(); }, [loadAll]);

  // Poll the translation job until it finishes, then reload the tracks.
  useEffect(() => {
    if (!translateJob || ['done', 'failed', 'cancelled'].includes(translateJob.status)) return;
    const t = setInterval(async () => {
      try {
        const j = await fetchJobProgress(translateJob.id);
        setTranslateJob(j);
        if (j.status === 'done') {
          const trs = await fetchTranslations(clip.id);
          setTranslations(trs);
          const next: Record<string, { start: number; end: number; text: string }[]> = {};
          for (const tr of trs) {
            next[tr.language] = tr.segments.map((s) => ({ start: s.start, end: s.end, text: s.text }));
          }
          setEditLines(next);
          setEditDirty({});
          setMessage(j.message ?? 'Translation ready — please review it before publishing.');
        } else if (j.status === 'failed') {
          setError(j.error ? `Translation failed: ${j.error}` : 'Translation failed — nothing was saved.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [translateJob, clip.id]);

  // Poll the translation re-render until it finishes, then reload the clip list.
  useEffect(() => {
    if (!renderJob || ['done', 'failed', 'cancelled'].includes(renderJob.status)) return;
    const t = setInterval(async () => {
      try {
        const j = await fetchJobProgress(renderJob.id);
        setRenderJob(j);
        if (j.status === 'done' && !renderNotified) {
          setRenderNotified(true);
          if (onTranslated) await onTranslated();
          setMessage(j.message ?? 'Re-rendered with the translated captions — the clip above is the new version.');
        } else if (j.status === 'failed') {
          setError(j.error ? `Re-render failed: ${j.error}` : 'Re-render failed — the original clip is unchanged.');
        }
      } catch { /* keep polling until the next tick */ }
    }, 2000);
    return () => clearInterval(t);
  }, [renderJob, renderNotified, onTranslated]);

  async function startTranslate() {
    if (!target) { setError('Choose a language to translate the captions into.'); return; }
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await translateClip(clip.id, target);
      if (res.cached && res.translation) {
        const trs = await fetchTranslations(clip.id);
        setTranslations(trs);
        const next: Record<string, { start: number; end: number; text: string }[]> = {};
        for (const tr of trs) {
          next[tr.language] = tr.segments.map((s) => ({ start: s.start, end: s.end, text: s.text }));
        }
        setEditLines(next);
        setMessage('Translation ready from the saved copy — the captions have not changed since the last translation, so no AI call was needed.');
      } else if (res.job) {
        setTranslateJob(res.job);
        setMessage(res.reused
          ? 'Translation is already running — showing its live progress.'
          : 'Translation queued — the AI is translating the captions.');
      }
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start the translation.'); }
    setBusy(false);
  }

  async function saveLines(lang: string) {
    const lines = editLines[lang] ?? [];
    if (lines.length === 0) { setError('A translation needs at least one line.'); return; }
    setSavingLang(lang); setMessage(''); setError('');
    try {
      const saved = await saveTranslationLines(clip.id, lang, lines.map((l) => ({ ...l, words: [] })));
      const tr = saved.translation;
      setTranslations((old) => old.map((t) => (t.language === lang ? tr : t)));
      setEditLines((old) => ({ ...old, [lang]: tr.segments.map((s) => ({ start: s.start, end: s.end, text: s.text })) }));
      setEditDirty((old) => ({ ...old, [lang]: false }));
      setMessage(`Edited ${lang.toUpperCase()} lines saved — re-render the clip to burn them in.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not save the edited lines.'); }
    setSavingLang('');
  }

  async function downloadSrt(lang: string) {
    setMessage(''); setError('');
    try {
      const url = await fetchMediaBlob(translationSrtUrl(clip.id, lang));
      const a = document.createElement('a');
      a.href = url;
      a.download = `${clip.title || clip.id}-${lang}.srt`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not download the SRT.'); }
  }

  async function startRender(lang: string) {
    setRenderNotified(false);
    setRenderingLang(lang);
    setBusy(true); setMessage(''); setError('');
    try {
      const res = await renderTranslation(clip.id, lang);
      setRenderJob(res.job);
      setMessage(`Re-render queued — burning the ${lang.toUpperCase()} captions into just this clip. No re-transcribe, no new AI call.${res.estimated_minutes != null ? ` Estimated cost: ${res.estimated_minutes} minutes.` : ''}`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start the re-render.'); }
    setBusy(false);
  }

  const translating = translateJob != null && !['done', 'failed', 'cancelled'].includes(translateJob.status);
  const rendering = renderJob != null && !['done', 'failed', 'cancelled'].includes(renderJob.status);
  const langName = (code: string) => languages.find((l) => l.code === code)?.name ?? code.toUpperCase();

  return (
    <div>
      <h3 className="text-base font-semibold">Caption translation — “{clip.title}”</h3>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Translate this clip&apos;s captions into another language with AI. The original captions are in{' '}
        {sourceLang ? `${sourceLang.name} (${sourceLang.native_name})` : sourceCode.toUpperCase()}.
        Translated captions show as sentence captions (translations carry no word timestamps).
        Nothing translates until you pick a language and press Translate.
      </p>
      {loading ? (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">Loading translations…</p>
      ) : loadError ? (
        <p role="alert" className="mt-3 text-sm text-red-300">{loadError}</p>
      ) : (
        <>
          {!canTranslate && (
            <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              Caption translation needs the Studio Pro plan — your {plan?.name ?? 'current'} plan does not include it.{' '}
              <Link className="underline" href="/dashboard/upgrade">Upgrade to Studio Pro</Link> to translate captions.
            </p>
          )}
          {!flagOn && (
            <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              Caption translation is temporarily turned off by the admin. Try again later.
            </p>
          )}
          {/* Language picker + explicit translate button */}
          <div className="mt-3 flex flex-wrap items-end gap-2">
            <div>
              <label className="field-label" htmlFor="translation-target">Translate captions into</label>
              <select
                id="translation-target"
                className="field w-56"
                value={target}
                disabled={!canTranslate || !flagOn || translating}
                onChange={(e) => { setTarget(e.target.value); setError(''); }}
              >
                <option value="">Choose a language…</option>
                {targets.map((l) => (
                  <option key={l.code} value={l.code}>{l.name} ({l.native_name})</option>
                ))}
              </select>
            </div>
            <button
              className="btn-brand justify-center"
              onClick={startTranslate}
              disabled={!canTranslate || !flagOn || translating || busy || !target}
              title={!canTranslate ? 'Caption translation needs the Studio Pro plan.' : !flagOn ? 'Caption translation is temporarily turned off.' : !target ? 'Choose a language first.' : undefined}
            >
              {translating ? 'Translating…' : 'Translate captions'}
            </button>
          </div>
          {targets.length === 0 && (
            <p className="mt-2 text-xs text-[var(--ss-muted)]">No other translation languages are enabled — ask an admin to enable one.</p>
          )}
          {translateJob && !['done', 'failed', 'cancelled'].includes(translateJob.status) && (
            <div className="mt-4"><LiveProgress jobId={translateJob.id} /></div>
          )}
          {renderJob && !['done', 'failed', 'cancelled'].includes(renderJob.status) && (
            <div className="mt-4"><LiveProgress jobId={renderJob.id} /></div>
          )}

          {/* Translated tracks */}
          {translations.length === 0 ? (
            <p className="mt-4 text-sm text-[var(--ss-muted)]">No translations yet for this clip.</p>
          ) : (
            <div className="mt-4 space-y-4">
              {translations.map((tr) => {
                const lines = editLines[tr.language] ?? tr.segments;
                return (
                  <div key={tr.language} className="rounded-lg border border-[var(--ss-line)] p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="text-sm font-medium">
                        {langName(tr.language)} ({tr.language.toUpperCase()})
                      </p>
                      {tr.mixed_language && (
                        <span className="chip chip-brand">Beta — mixed-language source</span>
                      )}
                      {tr.edited && <span className="chip">Edited</span>}
                      <span className="text-xs text-[var(--ss-faint)]">
                        {tr.tokens_used} tokens{tr.tokens_estimated ? ' (estimated)' : ''}
                      </span>
                    </div>
                    <p className="mt-1 text-xs text-amber-300">{tr.ai_label || 'AI translation. Please review before publishing.'}</p>
                    <p className="mt-1 text-xs text-[var(--ss-muted)]">
                      Translated captions show as sentence captions. Review every line below before publishing — AI translation can be wrong.
                    </p>
                    <div className="mt-3 space-y-2">
                      {lines.map((ln, i) => (
                        <div key={`${tr.language}-${i}`} className="flex items-start gap-2">
                          <span className="w-20 shrink-0 pt-2 text-right text-xs tabular-nums text-[var(--ss-faint)]">
                            {ln.start.toFixed(1)}s – {ln.end.toFixed(1)}s
                          </span>
                          <div className="min-w-0 flex-1">
                            <input
                              className="field w-full"
                              value={ln.text}
                              aria-label={`Translated line ${i + 1} (${tr.language})`}
                              onChange={(e) => {
                                const next = [...lines];
                                next[i] = { ...next[i], text: e.target.value };
                                setEditLines((old) => ({ ...old, [tr.language]: next }));
                                setEditDirty((old) => ({ ...old, [tr.language]: true }));
                              }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <button
                        className="btn-outline justify-center"
                        onClick={() => saveLines(tr.language)}
                        disabled={savingLang === tr.language || !editDirty[tr.language]}
                      >
                        {savingLang === tr.language ? 'Saving…' : 'Save edited lines'}
                      </button>
                      <button className="btn-outline justify-center" onClick={() => downloadSrt(tr.language)}>
                        Download {tr.language.toUpperCase()} SRT
                      </button>
                      <button
                        className="btn-brand justify-center"
                        onClick={() => startRender(tr.language)}
                        disabled={!canTranslate || !flagOn || rendering || busy}
                        title={!canTranslate ? 'Caption translation needs the Studio Pro plan.' : undefined}
                      >
                        {rendering && renderingLang === tr.language ? 'Re-rendering…' : 'Re-render with this translation'}
                      </button>
                    </div>
                    {editDirty[tr.language] && (
                      <p className="mt-2 text-xs text-amber-300">Unsaved edits — save the lines before re-rendering, or the re-render uses the last saved lines.</p>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
          {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
          <p className="mt-3 text-xs text-[var(--ss-faint)]">
            Translations are AI-generated — always review them before publishing. The server checks your plan on every translate and
            re-render; the lock above is only a shortcut. Re-rendering burns the saved translation into just this clip — the transcript
            is reused, nothing is re-transcribed and no new AI call is made.
          </p>
        </>
      )}
    </div>
  );
}

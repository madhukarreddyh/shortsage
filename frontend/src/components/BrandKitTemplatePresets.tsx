'use client';
import { useState } from 'react';
import Link from 'next/link';
import {
  BrandKitError, createTemplate, deleteTemplate, presetPreviewStyle,
  saveColours, setDefaultTemplate,
  type BrandColours, type BrandPreset, type BrandTemplate,
} from '@/lib/brandkit';

/** One preset card: a sample caption line rendered in the preset's
 *  own colours and sizes, so the user sees the look before applying. */
function PresetCard({
  preset,
  applied,
  busy,
  onApply,
}: {
  preset: BrandPreset;
  applied: boolean;
  busy: boolean;
  onApply: (preset: BrandPreset) => void;
}) {
  const style = presetPreviewStyle(preset.caption_style);
  const isLowerThird = preset.caption_style === 'news-lower-third';
  return (
    <div className="flex flex-col rounded-lg border border-[var(--ss-line)] p-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-base font-semibold">{preset.name}</p>
        {applied && <span className="chip-brand rounded-full border px-2 py-0.5 text-xs font-semibold">Applied</span>}
      </div>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">{preset.description}</p>
      {/* Sample caption preview, in the preset's real colours. */}
      <div className="mt-3 flex min-h-24 items-end justify-center overflow-hidden rounded-lg bg-black p-4">
        <p
          className="text-center leading-snug"
          style={{
            color: preset.brand_colours.secondary,
            fontSize: style.fontSize,
            fontWeight: style.fontWeight,
            fontStyle: style.italic ? 'italic' : 'normal',
            textShadow: '2px 2px 0 #000, 2px 2px 4px rgba(0,0,0,0.8)',
            background: style.backgroundBox ? 'rgba(0,0,0,0.55)' : 'transparent',
            padding: style.backgroundBox ? '2px 8px' : 0,
            borderRadius: 6,
          }}
        >
          {isLowerThird ? 'Breaking: the quick brown ' : 'The quick brown '}
          <span style={{ color: preset.brand_colours.highlight }}>fox</span>
          {isLowerThird ? ' fox jumps' : ' jumps'}
        </p>
      </div>
      <button
        type="button"
        className="btn-brand mt-3 justify-center"
        disabled={busy}
        onClick={() => onApply(preset)}
      >
        {applied ? 'Applied' : 'Apply this style'}
      </button>
    </div>
  );
}

/** Templates — the 6 preset cards, "Save current as template" form,
 *  and the user's saved templates with delete / set-as-default. */
export default function BrandKitTemplatePresets({
  presets,
  templates,
  defaultTemplateId,
  colours,
  appliedPresetId,
  maxTemplates,
  onColoursChange,
  onAppliedPresetChange,
  onTemplatesChange,
  onDefaultChange,
}: {
  presets: BrandPreset[];
  templates: BrandTemplate[];
  defaultTemplateId: string | null;
  colours: BrandColours;
  appliedPresetId: string | null;
  maxTemplates: number;
  onColoursChange: (colours: BrandColours) => void;
  onAppliedPresetChange: (id: string | null) => void;
  onTemplatesChange: (templates: BrandTemplate[]) => void;
  onDefaultChange: (id: string | null) => void;
}) {
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [templateName, setTemplateName] = useState('');
  const [captionStyle, setCaptionStyle] = useState(presets[0]?.caption_style ?? 'bold-pop');
  const [cropMode, setCropMode] = useState('centre');

  const atLimit = templates.length >= maxTemplates;

  async function applyPreset(preset: BrandPreset) {
    setError(''); setMessage('');
    setBusy(true);
    try {
      // Applying a style sets the brand colours for new projects.
      const saved = await saveColours(preset.brand_colours);
      onColoursChange(saved);
      onAppliedPresetChange(preset.id);
      setCaptionStyle(preset.caption_style);
      setMessage(`“${preset.name}” applied — new projects will use these colours.`);
    } catch (e) {
      if (e instanceof BrandKitError && e.status === 401) window.location.href = '/login';
      setError(e instanceof Error ? e.message : 'Could not apply that style. Try again.');
    }
    setBusy(false);
  }

  async function saveTemplate() {
    const name = templateName.trim();
    if (!name) { setError('Give your template a name first.'); return; }
    setError(''); setMessage('');
    setBusy(true);
    try {
      const saved = await createTemplate({
        name,
        caption_style: captionStyle,
        crop_mode: cropMode,
        colours,
        logo_id: null,
        font_id: null,
      });
      onTemplatesChange([...templates, saved]);
      setTemplateName('');
      setMessage(`Template “${saved.name}” saved.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the template.');
    }
    setBusy(false);
  }

  async function handleDelete(t: BrandTemplate) {
    if (!window.confirm(`Delete the template “${t.name}”?`)) return;
    setError(''); setMessage('');
    setBusy(true);
    try {
      await deleteTemplate(t.id);
      onTemplatesChange(templates.filter((x) => x.id !== t.id));
      if (defaultTemplateId === t.id) onDefaultChange(null);
      setMessage(`Template “${t.name}” deleted.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete the template.');
    }
    setBusy(false);
  }

  async function handleSetDefault(t: BrandTemplate) {
    setError(''); setMessage('');
    setBusy(true);
    try {
      await setDefaultTemplate(t.id);
      onDefaultChange(t.id);
      setMessage(`“${t.name}” is now the default for new projects.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not set the default template.');
    }
    setBusy(false);
  }

  return (
    <div>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        A template is a saved look: caption style, crop and colours. Pick a ready-made
        style below, or save your current colours as your own template.
      </p>

      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {presets.map((preset) => (
          <PresetCard
            key={preset.id}
            preset={preset}
            applied={appliedPresetId === preset.id}
            busy={busy}
            onApply={(p) => void applyPreset(p)}
          />
        ))}
      </div>

      {/* Save current as template */}
      <div className="mt-5 rounded-lg border border-[var(--ss-line)] p-4">
        <p className="text-sm font-medium">Save your current colours as a template</p>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          Saves your current brand colours ({colours.primary}, {colours.secondary}, {colours.highlight})
          with the caption style and crop you pick here.
        </p>
        {atLimit ? (
          <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
            You have used all {maxTemplates} template{maxTemplates === 1 ? '' : 's'} on your plan. Delete one to save another, or{' '}
            <Link href="/dashboard/upgrade" className="font-semibold underline">upgrade</Link>{' '}
            for more.
          </p>
        ) : (
          <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label className="field-label" htmlFor="tpl-name">Template name</label>
              <input id="tpl-name" type="text" className="field" placeholder="e.g. My channel look" value={templateName} onChange={(e) => setTemplateName(e.target.value)} />
            </div>
            <div>
              <label className="field-label" htmlFor="tpl-style">Caption style</label>
              <select id="tpl-style" className="field" value={captionStyle} onChange={(e) => setCaptionStyle(e.target.value)}>
                {presets.map((p) => <option key={p.id} value={p.caption_style}>{p.name}</option>)}
              </select>
            </div>
            <div>
              <label className="field-label" htmlFor="tpl-crop">Crop</label>
              <select id="tpl-crop" className="field" value={cropMode} onChange={(e) => setCropMode(e.target.value)}>
                <option value="centre">Centre crop</option>
                <option value="face">Face-centred crop</option>
                <option value="fit">Fit whole video (blurred sides)</option>
              </select>
            </div>
          </div>
        )}
        <button type="button" className="btn-brand mt-3 justify-center" disabled={busy || atLimit} onClick={() => void saveTemplate()}>
          Save as template
        </button>
        <p className="mt-2 text-xs text-[var(--ss-faint)]">{templates.length} of {maxTemplates} template{maxTemplates === 1 ? '' : 's'} used.</p>
      </div>

      {/* Saved templates */}
      <p className="mt-5 text-sm font-medium">Your templates</p>
      {templates.length === 0 ? (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">No saved templates yet.</p>
      ) : (
        <ul className="mt-2 space-y-2">
          {templates.map((t) => (
            <li key={t.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--ss-line)] p-3">
              <div className="flex items-center gap-2">
                <span className="inline-block h-5 w-5 rounded-full border border-[var(--ss-line)]" style={{ background: t.colours.highlight }} aria-hidden="true" />
                <div>
                  <p className="text-sm font-semibold">{t.name}</p>
                  <p className="text-xs text-[var(--ss-faint)]">{t.caption_style} · {t.crop_mode}</p>
                </div>
                {defaultTemplateId === t.id && <span className="chip-brand rounded-full border px-2 py-0.5 text-xs font-semibold">Default</span>}
              </div>
              <div className="flex gap-2">
                {defaultTemplateId !== t.id && (
                  <button type="button" className="btn-outline !px-2 !py-1 text-xs" disabled={busy} onClick={() => void handleSetDefault(t)}>
                    Set as default
                  </button>
                )}
                <button type="button" className="btn-outline !px-2 !py-1 text-xs" disabled={busy} onClick={() => void handleDelete(t)}>
                  Delete
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
    </div>
  );
}

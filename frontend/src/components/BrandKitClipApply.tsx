'use client';
import { useEffect, useState } from 'react';
import {
  applyTemplate, BrandKitError, fetchBrandKit,
  type BrandPreset, type BrandTemplate, type ResolvedTemplate,
} from '@/lib/brandkit';

/** Brand Kit in the clip editor (Phase 6). Lets the user apply one of
 *  their saved templates — or one of the six built-in presets — to the
 *  selected clip. Applying sets the caption style and colours in the
 *  caption editor above; the user then presses "Save & re-render with
 *  this style" to re-render (a re-render only, never a re-transcribe).
 *  The template's crop mode is shown but not applied here — the crop
 *  is set separately in the Smart reframe editor. The user's logo,
 *  intro and outro are applied by the server at render time, so they
 *  need no button here. */
export default function BrandKitClipApply({
  onApply,
}: {
  onApply: (resolved: ResolvedTemplate) => void;
}) {
  const [templates, setTemplates] = useState<BrandTemplate[]>([]);
  const [presets, setPresets] = useState<BrandPreset[]>([]);
  const [defaultTemplateId, setDefaultTemplateId] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState('');
  const [loading, setLoading] = useState(true);
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const kit = await fetchBrandKit();
        if (!alive) return;
        setTemplates(kit.templates);
        setPresets(kit.presets);
        setDefaultTemplateId(kit.default_template_id);
        const first = kit.templates[0]?.id ?? kit.presets[0]?.id ?? '';
        setSelectedId(kit.default_template_id ?? first);
      } catch (e) {
        if (!alive) return;
        // A 401 means the session is gone; the page already handles
        // sign-in elsewhere. Anything else is just "brand kit not
        // reachable" — the clip editor still works without it.
        if (!(e instanceof BrandKitError && e.status === 401)) setOffline(true);
      }
      if (alive) setLoading(false);
    })();
    return () => { alive = false; };
  }, []);

  async function applySelected() {
    if (!selectedId) return;
    setError(''); setMessage('');
    setBusy(true);
    try {
      const resolved = await applyTemplate(selectedId);
      onApply(resolved);
      const name = templates.find((t) => t.id === selectedId)?.name
        ?? presets.find((p) => p.id === selectedId)?.name ?? 'Template';
      setMessage(`Applied "${name}" — press "Save & re-render with this style" above to re-render the clip.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not apply that template.');
    }
    setBusy(false);
  }

  const selectedTemplate = templates.find((t) => t.id === selectedId);
  const selectedPreset = presets.find((p) => p.id === selectedId);
  const cropLabel = selectedTemplate
    ? { center: 'Centre crop', face_track: 'Face tracking', manual: 'Manual crop', two_person: 'Two-person', fit_blur: 'Fit with blurred background' }[selectedTemplate.crop_mode] ?? selectedTemplate.crop_mode
    : '';

  if (loading) {
    return (
      <div>
        <h3 className="text-base font-semibold">Brand kit</h3>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">Loading your templates…</p>
      </div>
    );
  }

  if (offline) {
    return (
      <div>
        <h3 className="text-base font-semibold">Brand kit</h3>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">Could not reach the brand kit server right now. Your templates are in the Brand Kit page — this clip still renders with the caption style above.</p>
      </div>
    );
  }

  const hasAny = templates.length > 0 || presets.length > 0;
  if (!hasAny) {
    return (
      <div>
        <h3 className="text-base font-semibold">Brand kit</h3>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">No templates yet. Save one from the <a className="underline" href="/dashboard/brand-kit">Brand Kit page</a> and it will show up here.</p>
      </div>
    );
  }

  return (
    <div>
      <h3 className="text-base font-semibold">Brand kit</h3>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Apply one of your templates — or a built-in preset — to this clip. It sets the caption style and colours above. Your logo, intro and outro are added by the server when the clip renders.
      </p>
      <div className="mt-3 flex flex-col gap-3 sm:flex-row">
        <div className="flex-1">
          <label className="field-label" htmlFor="bk-apply-select">Template or preset</label>
          <select id="bk-apply-select" className="field" value={selectedId} onChange={(e) => setSelectedId(e.target.value)}>
            {templates.length > 0 && (
              <optgroup label="Your templates">
                {templates.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}{t.id === defaultTemplateId ? ' (default)' : ''}</option>
                ))}
              </optgroup>
            )}
            {presets.length > 0 && (
              <optgroup label="Built-in presets">
                {presets.map((p) => (
                  <option key={p.id} value={p.id}>{p.name}</option>
                ))}
              </optgroup>
            )}
          </select>
        </div>
        <button type="button" className="btn-brand justify-center sm:self-end" onClick={() => void applySelected()} disabled={busy || !selectedId}>
          {busy ? 'Applying…' : 'Apply to this clip'}
        </button>
      </div>
      {cropLabel && (
        <p className="mt-2 text-xs text-[var(--ss-muted)]">This template uses {cropLabel}. The crop is set in the Smart reframe editor above — it is not changed by applying a template.</p>
      )}
      {!cropLabel && selectedPreset && (
        <p className="mt-2 text-xs text-[var(--ss-muted)]">Presets set the caption style and colours only.</p>
      )}
      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
    </div>
  );
}

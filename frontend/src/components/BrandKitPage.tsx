'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import BrandKitLogoUploader from '@/components/BrandKitLogoUploader';
import BrandKitFontUploader from '@/components/BrandKitFontUploader';
import BrandKitTemplatePresets from '@/components/BrandKitTemplatePresets';
import BrandKitIntroOutroUploader from '@/components/BrandKitIntroOutroUploader';
import {
  BrandKitError, DEFAULT_COLOURS, FALLBACK_LIMITS, FALLBACK_PRESETS,
  fetchBrandKit, saveColours,
  type BrandColours, type BrandKit,
} from '@/lib/brandkit';

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="surface p-4 sm:p-5">
      <h2 className="text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

/** Brand Kit page content. Loads GET /api/brandkit; when the server
 *  cannot be reached it falls back to the built-in preset list and
 *  empty sections so the page still renders (the server is the real
 *  gate — it will refuse with an honest error if a plan does not
 *  allow something). */
export default function BrandKitPage() {
  const router = useRouter();
  const [kit, setKit] = useState<BrandKit | null>(null);
  const [offline, setOffline] = useState(false);
  const [loading, setLoading] = useState(true);
  const [colours, setColours] = useState<BrandColours>(DEFAULT_COLOURS);
  const [appliedPresetId, setAppliedPresetId] = useState<string | null>(null);
  const [colourError, setColourError] = useState('');
  const [colourMessage, setColourMessage] = useState('');
  const [colourBusy, setColourBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const data = await fetchBrandKit();
        if (!alive) return;
        setKit(data);
        setColours(data.colours);
        const match = (data.presets ?? []).find(
          (p) => p.brand_colours.highlight === data.colours.highlight
            && p.brand_colours.primary === data.colours.primary,
        );
        if (match) setAppliedPresetId(match.id);
      } catch (e) {
        if (e instanceof BrandKitError && e.status === 401) { router.push('/login'); return; }
        if (!alive) return;
        // Offline / backend not live yet: built-in presets, empty kit.
        setOffline(true);
        setKit({
          colours: DEFAULT_COLOURS,
          logo: null,
          fonts: [],
          templates: [],
          default_template_id: null,
          intro: null,
          outro: null,
          limits: FALLBACK_LIMITS,
          presets: FALLBACK_PRESETS,
        });
      }
      if (alive) setLoading(false);
    })();
    return () => { alive = false; };
  }, [router]);

  function updateKit(patch: Partial<BrandKit>) {
    setKit((prev) => (prev ? { ...prev, ...patch } : prev));
  }

  async function saveColourChanges() {
    setColourError(''); setColourMessage('');
    setColourBusy(true);
    try {
      const saved = await saveColours(colours);
      setColours(saved);
      updateKit({ colours: saved });
      setColourMessage('Brand colours saved — new projects will use them.');
    } catch (e) {
      if (e instanceof BrandKitError && e.status === 401) { router.push('/login'); return; }
      setColourError(e instanceof Error ? e.message : 'Could not save the colours.');
    }
    setColourBusy(false);
  }

  if (loading) {
    return (
      <div>
        <h1 className="text-2xl font-bold">Brand Kit</h1>
        <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading your brand kit…</p>
      </div>
    );
  }

  if (!kit) return null;
  const presets = kit.presets.length > 0 ? kit.presets : FALLBACK_PRESETS;

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-bold">Brand Kit</h1>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          Your logo, colours, fonts and styles in one place. New projects start with
          these — and you can pick a different template for any single clip later.
        </p>
      </div>

      {offline && (
        <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          Could not reach the server, so this page is showing the built-in styles. Your
          saved brand kit will appear here when you are back online — nothing you save
          right now will stick until then.
        </p>
      )}

      <Section title="Logo">
        <BrandKitLogoUploader
          logo={kit.logo}
          maxLogos={kit.limits.max_logos}
          onLogoChange={(logo) => updateKit({ logo })}
        />
      </Section>

      <Section title="Brand colours">
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          Saved as the defaults for new projects. Pick a colour or type a hex code.
        </p>
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div>
            <label className="field-label" htmlFor="col-primary">Main colour</label>
            <div className="flex gap-2">
              <input id="col-primary" type="color" className="h-10 shrink-0 rounded-lg border border-[var(--ss-line-strong)]" style={{ width: 56, padding: 4, background: 'var(--ss-canvas)' }} value={colours.primary} onChange={(e) => setColours({ ...colours, primary: e.target.value })} />
              <input type="text" className="field min-w-0 flex-1" aria-label="Main colour hex code" value={colours.primary} onChange={(e) => setColours({ ...colours, primary: e.target.value })} />
            </div>
          </div>
          <div>
            <label className="field-label" htmlFor="col-secondary">Caption text colour</label>
            <div className="flex gap-2">
              <input id="col-secondary" type="color" className="h-10 shrink-0 rounded-lg border border-[var(--ss-line-strong)]" style={{ width: 56, padding: 4, background: 'var(--ss-canvas)' }} value={colours.secondary} onChange={(e) => setColours({ ...colours, secondary: e.target.value })} />
              <input type="text" className="field min-w-0 flex-1" aria-label="Caption text colour hex code" value={colours.secondary} onChange={(e) => setColours({ ...colours, secondary: e.target.value })} />
            </div>
          </div>
          <div>
            <label className="field-label" htmlFor="col-highlight">Caption highlight colour</label>
            <div className="flex gap-2">
              <input id="col-highlight" type="color" className="h-10 shrink-0 rounded-lg border border-[var(--ss-line-strong)]" style={{ width: 56, padding: 4, background: 'var(--ss-canvas)' }} value={colours.highlight} onChange={(e) => setColours({ ...colours, highlight: e.target.value })} />
              <input type="text" className="field min-w-0 flex-1" aria-label="Caption highlight colour hex code" value={colours.highlight} onChange={(e) => setColours({ ...colours, highlight: e.target.value })} />
            </div>
          </div>
        </div>
        {/* Live caption preview in the chosen colours. */}
        <div className="mt-4 overflow-hidden rounded-lg bg-black">
          <div className="flex min-h-24 items-end justify-center p-4">
            <p className="text-center text-lg font-bold leading-snug" style={{ color: colours.secondary, textShadow: '2px 2px 0 #000, 2px 2px 4px rgba(0,0,0,0.8)' }}>
              The quick brown <span style={{ color: colours.highlight }}>fox</span> jumps
            </p>
          </div>
          <p className="border-t border-white/10 px-3 py-1 text-center text-[11px] text-white/60">Preview — your colours on a caption</p>
        </div>
        <button type="button" className="btn-brand mt-3 justify-center" disabled={colourBusy} onClick={() => void saveColourChanges()}>
          {colourBusy ? 'Saving…' : 'Save colours'}
        </button>
        {colourError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{colourError}</p>}
        {colourMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{colourMessage}</p>}
      </Section>

      <Section title="Custom fonts">
        <BrandKitFontUploader
          fonts={kit.fonts}
          maxFonts={kit.limits.max_fonts}
          onFontsChange={(fonts) => updateKit({ fonts })}
        />
      </Section>

      <Section title="Templates">
        <BrandKitTemplatePresets
          presets={presets}
          templates={kit.templates}
          defaultTemplateId={kit.default_template_id}
          colours={colours}
          appliedPresetId={appliedPresetId}
          maxTemplates={kit.limits.max_templates}
          onColoursChange={(c) => { setColours(c); updateKit({ colours: c }); }}
          onAppliedPresetChange={setAppliedPresetId}
          onTemplatesChange={(templates) => updateKit({ templates })}
          onDefaultChange={(id) => updateKit({ default_template_id: id })}
        />
      </Section>

      <Section title="Intro & outro">
        <BrandKitIntroOutroUploader
          intro={kit.intro}
          outro={kit.outro}
          introOutroAllowed={kit.limits.intro_outro > 0}
          onIntroChange={(intro) => updateKit({ intro })}
          onOutroChange={(outro) => updateKit({ outro })}
        />
      </Section>
    </div>
  );
}

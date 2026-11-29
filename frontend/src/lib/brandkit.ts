/** Brand Kit (Phase 6) — API helpers.
 *
 * Calls the brand-kit endpoints with fetch + credentials: 'include'
 * and the signed-in user's token (same pattern as publishClip in
 * lib/api.ts). A 401 tries ONE token refresh and retries; if that
 * fails the session is cleared and a BrandKitError(401) is thrown —
 * the page then sends the user to /login.
 *
 * The backend may not be live yet: callers treat a failed
 * fetchBrandKit as "offline" and fall back to FALLBACK_PRESETS so
 * the page still renders. Never import this from lib/api.ts — the
 * file is standalone so a parallel agent can edit api.ts freely.
 *
 * TRANSLATION LAYER: the backend (backend/app/brandkit.py, covered
 * by test_phase6_brandkit.py) is the source of truth for API shapes,
 * and the components keep their own display shapes. This module
 * converts between the two at the API boundary:
 *   - colours: backend {primary, secondary, caption_highlight}
 *              <-> display {primary, secondary, highlight}
 *   - logo: backend size/opacity are fractions (0.14 / 1.0)
 *           <-> display size/opacity are percents (14 / 100); the
 *           display url is /api/brandkit/logo/file
 *   - font: backend {filename, ...} <-> display {name, coverage_warnings[]}
 *   - limits: backend {logos, fonts, templates, intro_outro: bool}
 *             <-> display {max_logos, max_fonts, max_templates, intro_outro: 0|1}
 *   - presets: backend caption_style is a dict, colours use
 *              caption_highlight <-> display caption_style is the preset
 *              id string, brand_colours uses highlight
 *   - templates: backend caption_style is a dict <-> display is a label
 *              (the preset id when it matches one, else 'Custom')
 *   - intro/outro: backend {duration_sec, path} <-> display
 *              {id, url: /api/brandkit/{kind}/file, duration}
 *   - crop modes: display 'centre'/'face'/'fit' <-> backend
 *              'center'/'face_track'/'fit_blur'
 *
 * Brand assets are applied by the server at render time (the render
 * endpoint applies the user's logo/intro/outro), so the browser never
 * needs the raw files — only the preview URLs above.
 */

const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

/** The brand files live on the API server, not the frontend origin:
 *  a relative url like /api/brandkit/logo/file would resolve against
 *  the page's origin (:3000) and 404. Prefix it with the API origin
 *  so <img> / <video> actually load the file. */
function apiUrl(path: string): string {
  if (!path) return path;
  if (path.startsWith('http://') || path.startsWith('https://')) return path;
  return `${API.replace(/\/$/, '')}${path}`;
}

export class BrandKitError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'BrandKitError';
    this.status = status;
  }
}

function errorDetail(data: unknown, fallback: string): string {
  const d = (data as { detail?: string | Record<string, unknown> }).detail;
  if (d && typeof d === 'object') {
    const msg = (d as { message?: unknown }).message;
    if (typeof msg === 'string' && msg) return msg;
  }
  return String(d ?? fallback);
}

async function brandFetch(path: string, init: RequestInit = {}): Promise<unknown> {
  const { authHeaders, refreshSession, clearSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const isForm = typeof FormData !== 'undefined' && init.body instanceof FormData;
  const headers: Record<string, string> = {
    ...(init.body && !isForm ? { 'Content-Type': 'application/json' } : {}),
    ...deviceHeaders(),
    ...authHeaders(),
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  };
  let r = await fetch(`${API}${path}`, { ...init, headers, credentials: 'include', cache: 'no-store' });
  if (r.status === 401) {
    const refreshed = await refreshSession();
    if (refreshed) {
      r = await fetch(`${API}${path}`, {
        ...init,
        headers: { ...headers, ...authHeaders() },
        credentials: 'include',
        cache: 'no-store',
      });
    }
  }
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) {
    clearSession();
    throw new BrandKitError(401, errorDetail(data, 'Your session expired. Sign in again.'));
  }
  if (!r.ok) throw new BrandKitError(r.status, errorDetail(data, `Request failed (${r.status})`));
  return data;
}

// --- Types (display shapes used by the components) -----------------------

export type BrandColours = { primary: string; secondary: string; highlight: string };

export type LogoCorner = 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right';

export type BrandLogo = {
  id: string;
  url: string;
  corner: LogoCorner;
  size: number; // percent of the clip width, 5–25
  opacity: number; // 0–100
};

export type BrandFont = {
  id: string;
  name: string;
  /** Characters the font cannot draw (e.g. Telugu letters). Shown
   *  as a warning next to the font; empty means full coverage. */
  coverage_warnings: string[];
};

export type BrandTemplate = {
  id: string;
  name: string;
  caption_style: string;
  crop_mode: string;
  colours: BrandColours;
  logo_id: string | null;
  font_id: string | null;
};

export type BrandPreset = {
  id: string;
  name: string;
  description: string;
  caption_style: string;
  brand_colours: BrandColours;
};

export type BrandClip = { id: string; url: string; duration: number };

export type BrandLimits = {
  max_logos: number;
  max_fonts: number;
  max_templates: number;
  /** 0 = intro/outro not on this plan; 1 = one intro + one outro. */
  intro_outro: number;
};

export type BrandKit = {
  colours: BrandColours;
  logo: BrandLogo | null;
  fonts: BrandFont[];
  templates: BrandTemplate[];
  default_template_id: string | null;
  intro: BrandClip | null;
  outro: BrandClip | null;
  limits: BrandLimits;
  presets: BrandPreset[];
};

/** A template resolved by the server for applying to a clip. The
 *  caption_style here is the full style dict the render path uses. */
export type ResolvedTemplate = {
  caption_style: Record<string, unknown>;
  crop_mode: string;
  colours: BrandColours;
  logo_id: string | null;
  font_id: string | null;
};

// --- Built-in fallback presets ------------------------------------------
// Used when GET /api/brandkit is unreachable (backend not live yet),
// so the page still renders and the user can see every style.

export const FALLBACK_PRESETS: BrandPreset[] = [
  {
    id: 'bold-pop',
    name: 'Bold Pop',
    description: 'Big bold words with a bright yellow highlight. Loud and clear.',
    caption_style: 'bold-pop',
    brand_colours: { primary: '#111111', secondary: '#FFFFFF', highlight: '#FFD60A' },
  },
  {
    id: 'clean-minimal',
    name: 'Clean Minimal',
    description: 'Smaller, plain white words. Quiet and tidy.',
    caption_style: 'clean-minimal',
    brand_colours: { primary: '#111111', secondary: '#FFFFFF', highlight: '#FFFFFF' },
  },
  {
    id: 'cinema',
    name: 'Cinema',
    description: 'Warm, movie-style words with a soft cream highlight.',
    caption_style: 'cinema',
    brand_colours: { primary: '#1A120B', secondary: '#FFF6E5', highlight: '#FFE8B3' },
  },
  {
    id: 'neon-night',
    name: 'Neon Night',
    description: 'Bright cyan highlight on dark. Made for night-time clips.',
    caption_style: 'neon-night',
    brand_colours: { primary: '#0B1220', secondary: '#E0F2FE', highlight: '#22D3EE' },
  },
  {
    id: 'news-lower-third',
    name: 'News Lower-Third',
    description: 'Short white words in a bar at the bottom, like the news.',
    caption_style: 'news-lower-third',
    brand_colours: { primary: '#0F172A', secondary: '#FFFFFF', highlight: '#FFFFFF' },
  },
];

/** Fallback limits when the server cannot be reached: everything
 *  looks available; the server is the real gate and will say no
 *  with an honest error if the plan does not allow it. */
export const FALLBACK_LIMITS: BrandLimits = { max_logos: 1, max_fonts: 3, max_templates: 5, intro_outro: 1 };

export const DEFAULT_COLOURS: BrandColours = { primary: '#111111', secondary: '#FFFFFF', highlight: '#FFD60A' };

/** How a preset's sample caption looks: size + weight per style.
 *  The highlight colour always comes from the preset's own
 *  brand_colours, so an API preset renders in its real colours. */
export function presetPreviewStyle(captionStyle: string): {
  fontSize: number;
  fontWeight: number;
  backgroundBox: boolean;
  italic: boolean;
} {
  switch (captionStyle) {
    case 'bold-pop':
      return { fontSize: 28, fontWeight: 800, backgroundBox: false, italic: false };
    case 'clean-minimal':
      return { fontSize: 18, fontWeight: 600, backgroundBox: false, italic: false };
    case 'cinema':
      return { fontSize: 24, fontWeight: 700, backgroundBox: false, italic: true };
    case 'neon-night':
      return { fontSize: 26, fontWeight: 800, backgroundBox: false, italic: false };
    case 'news-lower-third':
      return { fontSize: 16, fontWeight: 600, backgroundBox: true, italic: false };
    default:
      return { fontSize: 22, fontWeight: 700, backgroundBox: false, italic: false };
  }
}

// --- Translation: backend shapes <-> display shapes ---------------------

/** The caption_style dicts of the five server presets
 *  (backend/app/brandkit.py PRESETS). Used to send a real dict when a
 *  template is saved from a preset id — the server validates
 *  caption_style as a dict, not a string. */
const PRESET_STYLE_DICTS: Record<string, Record<string, unknown>> = {
  'bold-pop': { font_size: 72, outline: 4, shadow: 2, highlight_color: '#FFD60A', text_color: '#FFFFFF', max_words_per_line: 4, position: 'bottom', animation: 'word_highlight', background_box: false },
  'clean-minimal': { font_size: 56, outline: 2, shadow: 1, highlight_color: '#FFFFFF', text_color: '#FFFFFF', max_words_per_line: 4, position: 'bottom', animation: 'word_highlight', background_box: false },
  'cinema': { font_size: 60, outline: 3, shadow: 2, highlight_color: '#FFE8B3', text_color: '#FFFFFF', max_words_per_line: 4, position: 'bottom', animation: 'word_highlight', background_box: false },
  'neon-night': { font_size: 72, outline: 4, shadow: 2, highlight_color: '#22D3EE', text_color: '#FFFFFF', max_words_per_line: 4, position: 'bottom', animation: 'word_highlight', background_box: false },
  'news-lower-third': { font_size: 52, outline: 3, shadow: 2, highlight_color: '#FFFFFF', text_color: '#FFFFFF', max_words_per_line: 4, position: 'bottom', animation: 'word_highlight', background_box: false },
};

const PRESET_DESCRIPTIONS: Record<string, string> = Object.fromEntries(
  FALLBACK_PRESETS.map((p) => [p.id, p.description]),
);

const CROP_MODE_TO_BACKEND: Record<string, string> = {
  centre: 'center', center: 'center',
  face: 'face_track', face_track: 'face_track',
  manual: 'manual', two_person: 'two_person',
  fit: 'fit_blur', fit_blur: 'fit_blur',
};

function toColours(c: Record<string, unknown> | null | undefined): BrandColours {
  const r = (c ?? {}) as Record<string, string>;
  return {
    primary: r.primary ?? DEFAULT_COLOURS.primary,
    secondary: r.secondary ?? DEFAULT_COLOURS.secondary,
    highlight: r.caption_highlight ?? r.highlight ?? DEFAULT_COLOURS.highlight,
  };
}

function toLogo(r: Record<string, unknown> | null | undefined): BrandLogo | null {
  if (!r) return null;
  const sizeFrac = typeof r.size === 'number' ? r.size : 0.14;
  const opacityFrac = typeof r.opacity === 'number' ? r.opacity : 1.0;
  return {
    id: String(r.id ?? ''),
    url: apiUrl(String(r.url ?? '/api/brandkit/logo/file')),
    corner: (String(r.corner ?? 'top-right') as LogoCorner),
    size: Math.round(sizeFrac * 100),
    opacity: Math.round(opacityFrac * 100),
  };
}

function toFont(r: Record<string, unknown> | null | undefined): BrandFont | null {
  if (!r) return null;
  return {
    id: String(r.id ?? ''),
    name: String(r.filename ?? r.name ?? 'Font'),
    coverage_warnings: Array.isArray(r.coverage_warnings) ? (r.coverage_warnings as string[]) : [],
  };
}

function toLimits(l: Record<string, unknown> | null | undefined): BrandLimits {
  const r = (l ?? {}) as Record<string, unknown>;
  const intro = r.intro_outro;
  return {
    max_logos: Number(r.max_logos ?? r.logos ?? FALLBACK_LIMITS.max_logos),
    max_fonts: Number(r.max_fonts ?? r.fonts ?? FALLBACK_LIMITS.max_fonts),
    max_templates: Number(r.max_templates ?? r.templates ?? FALLBACK_LIMITS.max_templates),
    intro_outro: typeof intro === 'boolean' ? (intro ? 1 : 0) : Number(intro ?? FALLBACK_LIMITS.intro_outro),
  };
}

function toPreset(p: Record<string, unknown>): BrandPreset {
  const colours = (p.colours ?? p.brand_colours ?? {}) as Record<string, unknown>;
  const id = String(p.id ?? '');
  return {
    id,
    name: String(p.name ?? id),
    description: PRESET_DESCRIPTIONS[id] ?? String(p.name ?? id),
    caption_style: id,
    brand_colours: toColours(colours),
  };
}

/** Display label for a saved template's caption_style (a dict on the
 *  server): the preset id when the style matches a preset, else 'Custom'. */
function styleLabel(style: unknown, presetId?: string | null): string {
  if (presetId) return String(presetId);
  if (typeof style === 'string') return style;
  if (style && typeof style === 'object') {
    const s = style as Record<string, unknown>;
    for (const [id, dict] of Object.entries(PRESET_STYLE_DICTS)) {
      if (dict.font_size === s.font_size && dict.outline === s.outline
        && dict.shadow === s.shadow && dict.highlight_color === s.highlight_color) return id;
    }
    return 'Custom';
  }
  return 'Custom';
}

function toTemplate(r: Record<string, unknown>): BrandTemplate {
  return {
    id: String(r.id ?? ''),
    name: String(r.name ?? ''),
    caption_style: styleLabel(r.caption_style, r.preset_id as string | null | undefined),
    crop_mode: String(r.crop_mode ?? 'center'),
    colours: toColours((r.colours ?? {}) as Record<string, unknown>),
    logo_id: (r.logo_id as string | null) ?? null,
    font_id: (r.font_id as string | null) ?? null,
  };
}

function toClip(r: Record<string, unknown> | null | undefined, kind: string): BrandClip | null {
  if (!r) return null;
  return {
    id: String(r.id ?? kind),
    url: apiUrl(String(r.url ?? `/api/brandkit/${kind}/file`)),
    duration: Number(r.duration_sec ?? r.duration ?? 0),
  };
}

function toBrandKit(data: Record<string, unknown>): BrandKit {
  return {
    colours: toColours(data.colours as Record<string, unknown>),
    logo: toLogo(data.logo as Record<string, unknown>),
    fonts: ((data.fonts as Record<string, unknown>[]) ?? []).map(toFont).filter((f): f is BrandFont => f !== null),
    templates: ((data.templates as Record<string, unknown>[]) ?? []).map(toTemplate),
    default_template_id: (data.default_template_id as string | null) ?? null,
    intro: toClip(data.intro as Record<string, unknown>, 'intro'),
    outro: toClip(data.outro as Record<string, unknown>, 'outro'),
    limits: toLimits(data.limits as Record<string, unknown>),
    presets: ((data.presets as Record<string, unknown>[]) ?? []).map(toPreset),
  };
}

function fromColours(c: BrandColours): Record<string, string> {
  return { primary: c.primary, secondary: c.secondary, caption_highlight: c.highlight };
}

function fromLogoSettings(patch: Partial<BrandLogo>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (patch.corner !== undefined) out.corner = patch.corner;
  // Display uses percents (5-25 / 20-100); the server takes fractions.
  if (patch.size !== undefined) out.size = patch.size / 100;
  if (patch.opacity !== undefined) out.opacity = patch.opacity / 100;
  return out;
}

// --- API calls ------------------------------------------------------------

/** Fetch a brand file (logo/intro/outro) with the user's token and
 *  return a blob object URL for <img>/<video>. The file endpoints
 *  need the Bearer token, which an <img> or <video> tag cannot send,
 *  so the page fetches the bytes itself. Revoke the URL when done
 *  (the components do this on unmount / when the file changes). */
async function brandFetchBlob(url: string): Promise<Blob> {
  const { authHeaders, refreshSession, clearSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const headers: Record<string, string> = { ...deviceHeaders(), ...authHeaders() };
  let r = await fetch(url, { headers, credentials: 'include', cache: 'no-store' });
  if (r.status === 401) {
    const refreshed = await refreshSession();
    if (refreshed) {
      r = await fetch(url, {
        headers: { ...headers, ...authHeaders() },
        credentials: 'include',
        cache: 'no-store',
      });
    }
  }
  if (r.status === 401) {
    clearSession();
    throw new BrandKitError(401, 'Your session expired. Sign in again.');
  }
  if (!r.ok) throw new BrandKitError(r.status, `Could not load the file (${r.status}).`);
  return r.blob();
}

export async function brandFileObjectUrl(url: string): Promise<string> {
  const blob = await brandFetchBlob(url);
  return URL.createObjectURL(blob);
}

/** Sample text for the glyph-coverage check: English plus Hindi and
 *  Telugu, so a Latin-only font warns about the missing characters. */
const COVERAGE_SAMPLE_TEXT = 'The quick brown fox jumps over the lazy dog. नमस्ते दुनिया. నమస్కారం ప్రపంచం.';

export async function checkFontCoverage(fontId: string, text: string = COVERAGE_SAMPLE_TEXT): Promise<string[]> {
  const data = (await brandFetch('/api/brandkit/fonts/coverage', {
    method: 'POST',
    body: JSON.stringify({ font_id: fontId, text }),
  })) as { missing?: string[] };
  return Array.isArray(data.missing) ? data.missing : [];
}

export async function fetchBrandKit(): Promise<BrandKit> {
  const data = (await brandFetch('/api/brandkit')) as Record<string, unknown>;
  return toBrandKit(data);
}

export async function fetchPresets(): Promise<BrandPreset[]> {
  const data = (await brandFetch('/api/brandkit/presets')) as { presets: Record<string, unknown>[] };
  return (data.presets ?? []).map(toPreset);
}

export async function uploadLogo(file: File): Promise<BrandLogo> {
  const form = new FormData();
  form.append('file', file);
  const data = (await brandFetch('/api/brandkit/logo', { method: 'POST', body: form })) as Record<string, unknown>;
  const logo = toLogo(data);
  if (!logo) throw new BrandKitError(500, 'Logo upload returned no logo.');
  return logo;
}

export async function updateLogoSettings(patch: {
  corner?: LogoCorner;
  size?: number;
  opacity?: number;
}): Promise<BrandLogo> {
  const data = (await brandFetch('/api/brandkit/logo/settings', {
    method: 'POST',
    body: JSON.stringify(fromLogoSettings(patch)),
  })) as Record<string, unknown>;
  const logo = toLogo(data);
  if (!logo) throw new BrandKitError(500, 'Logo settings returned no logo.');
  return logo;
}

export async function deleteLogo(): Promise<void> {
  await brandFetch('/api/brandkit/logo', { method: 'DELETE' });
}

export async function saveColours(colours: BrandColours): Promise<BrandColours> {
  const data = (await brandFetch('/api/brandkit/colours', {
    method: 'POST',
    body: JSON.stringify(fromColours(colours)),
  })) as { colours?: Record<string, unknown> };
  return toColours((data.colours ?? data) as Record<string, unknown>);
}

export async function uploadFont(file: File): Promise<BrandFont> {
  const form = new FormData();
  form.append('file', file);
  const data = (await brandFetch('/api/brandkit/fonts', { method: 'POST', body: form })) as Record<string, unknown>;
  const font = toFont(data);
  if (!font) throw new BrandKitError(500, 'Font upload returned no font.');
  // Glyph-coverage check: a Latin-only font warns about Hindi/Telugu
  // characters it cannot render.
  try {
    font.coverage_warnings = await checkFontCoverage(font.id);
  } catch {
    font.coverage_warnings = [];
  }
  return font;
}

export async function deleteFont(id: string): Promise<void> {
  await brandFetch(`/api/brandkit/fonts/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export async function createTemplate(body: {
  name: string;
  caption_style: string;
  crop_mode: string;
  colours: BrandColours;
  logo_id: string | null;
  font_id: string | null;
}): Promise<BrandTemplate> {
  // The server takes a caption_style DICT (not the preset id string) and
  // the backend crop-mode names ('center' / 'face_track' / 'fit_blur').
  const styleDict = PRESET_STYLE_DICTS[body.caption_style] ?? null;
  const payload: Record<string, unknown> = {
    name: body.name,
    caption_style: styleDict,
    crop_mode: CROP_MODE_TO_BACKEND[body.crop_mode] ?? body.crop_mode,
    colours: fromColours(body.colours),
    logo_id: body.logo_id ?? null,
    font_id: body.font_id ?? null,
  };
  const data = (await brandFetch('/api/brandkit/templates', {
    method: 'POST',
    body: JSON.stringify(payload),
  })) as Record<string, unknown>;
  return toTemplate(data);
}

export async function deleteTemplate(id: string): Promise<void> {
  await brandFetch(`/api/brandkit/templates/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export async function setDefaultTemplate(id: string): Promise<void> {
  await brandFetch(`/api/brandkit/templates/${encodeURIComponent(id)}/set-default`, { method: 'POST' });
}

/** Resolve a template (or preset) to the full style the server will
 *  apply: caption_style dict, crop mode and colours. */
export async function applyTemplate(templateId: string): Promise<ResolvedTemplate> {
  const data = (await brandFetch(`/api/brandkit/templates/${encodeURIComponent(templateId)}/apply`, { method: 'POST' })) as Record<string, unknown>;
  return {
    caption_style: (data.caption_style ?? {}) as Record<string, unknown>,
    crop_mode: String(data.crop_mode ?? 'center'),
    colours: toColours((data.colours ?? {}) as Record<string, unknown>),
    logo_id: (data.logo_id as string | null) ?? null,
    font_id: (data.font_id as string | null) ?? null,
  };
}

export async function uploadIntro(file: File): Promise<BrandClip> {
  const form = new FormData();
  form.append('file', file);
  const data = (await brandFetch('/api/brandkit/intro', { method: 'POST', body: form })) as Record<string, unknown>;
  const clip = toClip(data, 'intro');
  if (!clip) throw new BrandKitError(500, 'Intro upload returned no clip.');
  return clip;
}

export async function uploadOutro(file: File): Promise<BrandClip> {
  const form = new FormData();
  form.append('file', file);
  const data = (await brandFetch('/api/brandkit/outro', { method: 'POST', body: form })) as Record<string, unknown>;
  const clip = toClip(data, 'outro');
  if (!clip) throw new BrandKitError(500, 'Outro upload returned no clip.');
  return clip;
}

export async function deleteIntro(): Promise<void> {
  await brandFetch('/api/brandkit/intro', { method: 'DELETE' });
}

export async function deleteOutro(): Promise<void> {
  await brandFetch('/api/brandkit/outro', { method: 'DELETE' });
}

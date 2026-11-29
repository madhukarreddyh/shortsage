/** Device fingerprint — a HASH, never raw device details.
 *
 * ShortSage collects a device fingerprint on register/login for
 * security / fraud prevention (one account per device). The signals
 * below are combined in the browser and reduced to a single SHA-256
 * hex string; the raw signals (user-agent, screen size, canvas
 * pixels, WebGL renderer, …) NEVER leave the browser — only the
 * hash is sent, as `device_fingerprint` in the register/login body.
 *
 * This is separate from the random device id in lib/device.ts
 * (`shortsage-device-id`, sent as the X-Device-Id header): both
 * signals go with every register/login request.
 *
 * Resilient by design: any failure (library-free, so the only
 * failure modes are a blocked canvas, a missing crypto API, or an
 * unusual browser) resolves to null and the caller simply sends no
 * fingerprint — signup/login are never blocked by fingerprinting.
 */

let cached: Promise<string | null> | null = null;

/** Small non-crypto fallback hash (FNV-1a) for browsers without
 *  crypto.subtle (non-secure contexts). Still a one-way hash of the
 *  joined signals — raw values never leave the browser. */
function fnv1aHex(input: string): string {
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  for (let i = 0; i < input.length; i++) {
    const c = input.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (c + 1), 0x01000193) >>> 0;
  }
  return `${h1.toString(16).padStart(8, '0')}${h2.toString(16).padStart(8, '0')}`;
}

async function sha256Hex(input: string): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return fnv1aHex(input);
  const bytes = await subtle.digest('SHA-256', new TextEncoder().encode(input));
  return Array.from(new Uint8Array(bytes))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');
}

/** Canvas fingerprint: a fixed drawing rendered off-screen. The
 *  pixel output varies by GPU/driver/font stack; only its hash is
 *  used (via the joined signal string). Guarded — a blocked canvas
 *  yields an empty string instead of throwing. */
function canvasSignal(): string {
  try {
    const canvas = document.createElement('canvas');
    canvas.width = 200;
    canvas.height = 50;
    const ctx = canvas.getContext('2d');
    if (!ctx) return '';
    ctx.textBaseline = 'top';
    ctx.font = '14px Arial, sans-serif';
    ctx.fillStyle = '#f60';
    ctx.fillRect(0, 0, 200, 50);
    ctx.fillStyle = '#069';
    ctx.fillText('ShortSage 🛡️ device check', 4, 4);
    ctx.fillStyle = 'rgba(102, 204, 0, 0.7)';
    ctx.fillText('ShortSage 🛡️ device check', 6, 18);
    return canvas.toDataURL();
  } catch {
    return '';
  }
}

/** WebGL renderer string (GPU model), when the debug extension is
 *  available. Guarded — returns '' when WebGL or the extension is
 *  blocked. */
function webglSignal(): string {
  try {
    const canvas = document.createElement('canvas');
    const gl = (canvas.getContext('webgl') ?? canvas.getContext('experimental-webgl')) as WebGLRenderingContext | null;
    if (!gl) return '';
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    if (!ext) return 'webgl-no-debug-info';
    const renderer = gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) as unknown;
    return typeof renderer === 'string' ? renderer : '';
  } catch {
    return '';
  }
}

function collectSignals(): string[] {
  const nav = window.navigator;
  const screenInfo = window.screen;
  let timezone = '';
  try {
    timezone = Intl.DateTimeFormat().resolvedOptions().timeZone ?? '';
  } catch {
    timezone = '';
  }
  return [
    nav.userAgent ?? '',
    nav.platform ?? '',
    nav.language ?? '',
    (nav.languages ?? []).join(','),
    String(screenInfo.width),
    String(screenInfo.height),
    String(screenInfo.colorDepth),
    String(window.devicePixelRatio ?? ''),
    timezone,
    String(new Date().getTimezoneOffset()),
    String(nav.hardwareConcurrency ?? ''),
    String((nav as Navigator & { deviceMemory?: number }).deviceMemory ?? ''),
    String(nav.maxTouchPoints ?? ''),
    canvasSignal(),
    webglSignal(),
  ];
}

/** The device fingerprint: SHA-256 hex of the joined stable browser
 *  signals. Cached per page load (the signals do not change mid-
 *  session). Resolves to null on any failure — callers must treat
 *  null as "send no fingerprint" and continue normally. */
export function getDeviceFingerprint(): Promise<string | null> {
  if (typeof window === 'undefined') return Promise.resolve(null);
  if (!cached) {
    cached = (async (): Promise<string | null> => {
      try {
        return await sha256Hex(collectSignals().join('‖'));
      } catch {
        return null;
      }
    })();
  }
  return cached;
}

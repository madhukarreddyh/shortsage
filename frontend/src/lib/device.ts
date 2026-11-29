/** Single-device identity for ShortSage.
 * The device id is a random UUID generated once in this browser and kept
 * in localStorage ('shortsage-device-id'). It is sent as the X-Device-Id
 * header on register/login, alongside the device fingerprint hash from
 * lib/fingerprint.ts (a SHA-256 hash of stable browser signals — the raw
 * signals never leave the browser). The server stores only the UUID, the
 * fingerprint hash, plus a truncated hash of the user-agent string.
 * One account per device is enforced server-side.
 */
export const DEVICE_ID_KEY = 'shortsage-device-id';
export const DEMO_EMAIL_KEY = 'shortsage-demo-email';

function randomId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID();
  return `dev-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function getDeviceId(): string {
  if (typeof window === 'undefined') return '';
  let id = window.localStorage.getItem(DEVICE_ID_KEY);
  if (!id) {
    id = randomId();
    window.localStorage.setItem(DEVICE_ID_KEY, id);
  }
  return id;
}

export function deviceHeaders(): Record<string, string> {
  const id = getDeviceId();
  return id ? { 'X-Device-Id': id } : {};
}

/** Local-dev demo identity. Real auth (Supabase) replaces this in Phase 2;
 * until then the dashboard pages ask for an email to act as "me". */
export function getDemoEmail(): string {
  if (typeof window === 'undefined') return '';
  return window.localStorage.getItem(DEMO_EMAIL_KEY) ?? '';
}

export function setDemoEmail(email: string): void {
  if (typeof window === 'undefined') return;
  window.localStorage.setItem(DEMO_EMAIL_KEY, email.trim().toLowerCase());
}

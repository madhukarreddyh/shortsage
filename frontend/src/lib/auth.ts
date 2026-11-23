/** ShortSage session — the Supabase access + refresh tokens.
 *
 * On login / register the backend returns a real Supabase session
 * ({access_token, refresh_token, expires_in, user}). It is stored
 * here, in localStorage under 'shortsage-auth', and sent as
 * `Authorization: Bearer <access_token>` on every authenticated API
 * call (see authenticatedFetch in lib/api.ts). The service key is
 * NEVER here — it lives only on the backend.
 *
 * Tokens are never logged. The access token lives ~1 hour; when the
 * API answers 401, authenticatedFetch calls refreshSession() once
 * (POST /api/auth/refresh with the refresh token) and retries. When
 * the refresh token is also dead, the session is cleared and the
 * user is sent back to /login.
 *
 * Pending country: at signup the user picks a country ONCE, but with
 * email confirmation on there is no session yet, so the country
 * cannot be saved with a Bearer token at that moment. AuthForm
 * stores the pick under 'shortsage-pending-country' and applies it
 * (setUserCountry) on the first successful login.
 */

const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export const SESSION_KEY = 'shortsage-auth';
export const PENDING_COUNTRY_KEY = 'shortsage-pending-country';

export type SessionUser = { id: string | null; email: string | null; name: string | null };

export type Session = {
  access_token: string;
  refresh_token: string | null;
  expires_in: number | null;
  /** Local epoch ms when the access token expires (from expires_in). */
  expires_at: number | null;
  user: SessionUser | null;
};

function isBrowser(): boolean {
  return typeof window !== 'undefined';
}

export function notifyAuthChange(): void {
  if (isBrowser()) window.dispatchEvent(new Event('shortsage-auth'));
}

/** Save a session as returned by /api/auth/login, /register or
 *  /refresh. Returns the stored session, or null when the payload
 *  carries no access token (e.g. register with email confirmation
 *  still pending — no session exists yet). */
export function saveSession(data: unknown): Session | null {
  if (!isBrowser() || !data || typeof data !== 'object') return null;
  const d = data as Record<string, unknown>;
  const accessToken = typeof d.access_token === 'string' ? d.access_token : '';
  if (!accessToken) return null;
  const expiresIn = typeof d.expires_in === 'number' ? d.expires_in : null;
  const rawUser = (d.user ?? null) as Record<string, unknown> | null;
  const session: Session = {
    access_token: accessToken,
    refresh_token: typeof d.refresh_token === 'string' ? d.refresh_token : null,
    expires_in: expiresIn,
    expires_at: expiresIn ? Date.now() + expiresIn * 1000 : null,
    user: rawUser
      ? {
          id: typeof rawUser.id === 'string' ? rawUser.id : null,
          email: typeof rawUser.email === 'string' ? rawUser.email : null,
          name: typeof rawUser.name === 'string' ? rawUser.name : null,
        }
      : null,
  };
  try {
    window.localStorage.setItem(SESSION_KEY, JSON.stringify(session));
  } catch {
    /* storage full/blocked — the user stays signed in for this tab only */
  }
  notifyAuthChange();
  return session;
}

export function getSession(): Session | null {
  if (!isBrowser()) return null;
  try {
    const raw = window.localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Session;
    if (!parsed || typeof parsed.access_token !== 'string' || !parsed.access_token) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function isSignedIn(): boolean {
  return getSession() !== null;
}

export function getSessionUser(): SessionUser | null {
  return getSession()?.user ?? null;
}

export function getAccessToken(): string | null {
  return getSession()?.access_token ?? null;
}

export function clearSession(): void {
  if (!isBrowser()) return;
  window.localStorage.removeItem(SESSION_KEY);
  notifyAuthChange();
}

/** `Authorization: Bearer <token>` when a session exists, else {}. */
export function authHeaders(): Record<string, string> {
  const token = getAccessToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/** Single-flight refresh: concurrent 401s share one /refresh call.
 *  On success the new session is saved and returned. On failure the
 *  session is cleared (the user must sign in again) and null is
 *  returned. Never throws, never logs tokens. */
let refreshPromise: Promise<Session | null> | null = null;

export async function refreshSession(): Promise<Session | null> {
  if (refreshPromise) return refreshPromise;
  refreshPromise = (async (): Promise<Session | null> => {
    const current = getSession();
    const refreshToken = current?.refresh_token;
    if (!refreshToken) {
      clearSession();
      return null;
    }
    try {
      const r = await fetch(`${API}/api/auth/refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });
      if (!r.ok) {
        clearSession();
        return null;
      }
      const data = (await r.json().catch(() => null)) as unknown;
      const saved = saveSession(data);
      if (!saved) clearSession();
      return saved;
    } catch {
      // Network down: keep the old session — the retry will 401 again
      // and the page can tell the user to sign in.
      return null;
    } finally {
      refreshPromise = null;
    }
  })();
  return refreshPromise;
}

/** Log out: clear the session (and any pending country) and go home. */
export function signOut(redirectTo = '/'): void {
  clearSession();
  if (isBrowser()) {
    window.localStorage.removeItem(PENDING_COUNTRY_KEY);
    window.location.href = redirectTo;
  }
}

/** Country picked at signup, applied on first login (see header). */
export function savePendingCountry(country: string): void {
  if (!isBrowser()) return;
  try {
    window.localStorage.setItem(PENDING_COUNTRY_KEY, country.toUpperCase());
  } catch {
    /* best effort */
  }
}

export function takePendingCountry(): string | null {
  if (!isBrowser()) return null;
  const value = window.localStorage.getItem(PENDING_COUNTRY_KEY);
  if (value) window.localStorage.removeItem(PENDING_COUNTRY_KEY);
  return value && /^[A-Z]{2}$/.test(value) ? value : null;
}

import { NextRequest, NextResponse } from 'next/server';

/** Maintenance gate for public pages.
 *
 * On each matched page request it asks the backend
 * (GET /api/maintenance/status) and rewrites to /maintenance while
 * maintenance is ON. Rules:
 * - FAIL OPEN: if the API cannot be reached (or answers anything
 *   unexpected), the request goes through normally — a backend
 *   hiccup must never show a maintenance page by itself.
 * - /handrika (admin) is never rewritten, so an admin can always
 *   reach the switch that turns maintenance off. The /maintenance
 *   page itself, API routes and static assets are excluded too.
 */
const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export async function middleware(request: NextRequest) {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 2000);
    const r = await fetch(`${API}/api/maintenance/status`, {
      cache: 'no-store',
      signal: controller.signal,
    });
    clearTimeout(timer);
    if (!r.ok) return NextResponse.next();
    const status = (await r.json()) as { enabled?: boolean };
    if (status.enabled) {
      return NextResponse.rewrite(new URL('/maintenance', request.url));
    }
    return NextResponse.next();
  } catch {
    return NextResponse.next();
  }
}

export const config = {
  matcher: [
    '/((?!api|_next/static|_next/image|favicon.ico|favicon.png|logo.png|og.png|icon.png|robots.txt|sitemap.xml|maintenance|handrika).*)',
  ],
};

import type { MetadataRoute } from 'next';

export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.

/** Every public, INDEXABLE route. The static list covers the
 *  built-in pages; visible admin-created custom pages come from
 *  GET /api/pages (footer source of truth) and are added as
 *  /{slug} — the fetch has a 1-hour revalidate and a silent
 *  fallback, so a down API never breaks the sitemap build.
 *
 *  Deliberately NOT listed: noindex routes (login, register is
 *  listed — it is indexable; forgot-password, verify-email,
 *  invite/accept, /developers/test, /share/*, /maintenance) and
 *  everything robots.txt disallows (/dashboard, /handrika, /api/).
 *  A sitemap entry for a noindex URL is ignored by search engines
 *  and wastes crawl budget. */
const STATIC_PAGES = [
  '', '/features', '/how-it-works', '/pricing', '/faq', '/contact',
  '/register', '/privacy', '/terms', '/refund', '/copyright',
  '/acceptable-use', '/cookies', '/data-deletion', '/developers', '/security',
];

export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const base = process.env.NEXT_PUBLIC_APP_URL ?? 'https://shortsage.example.com';
  const api = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
  const urls = new Set(STATIC_PAGES);
  try {
    const r = await fetch(`${api}/api/pages`, { next: { revalidate: 3600 } });
    if (r.ok) {
      const data = (await r.json()) as { pages?: { slug: string }[] };
      for (const p of data.pages ?? []) {
        if (p.slug && /^[a-z0-9][a-z0-9-]*$/.test(p.slug)) urls.add(`/${p.slug}`);
      }
    }
  } catch {
    // The API is down or unreachable — the static list still ships.
  }
  return [...urls].map((p) => ({
    url: `${base}${p || '/'}`,
    lastModified: new Date(),
    changeFrequency: 'weekly' as const,
    priority: p === '' ? 1 : 0.8,
  }));
}

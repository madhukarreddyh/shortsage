import type { MetadataRoute } from 'next';

export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.

export default function robots(): MetadataRoute.Robots {
  const base = process.env.NEXT_PUBLIC_APP_URL ?? 'https://shortsage.example.com';
  return { rules: [{ userAgent: '*', allow: '/', disallow: ['/dashboard', '/handrika', '/api/'] }], sitemap: `${base}/sitemap.xml` };
}

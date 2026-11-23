import type { MetadataRoute } from 'next';

export default function robots(): MetadataRoute.Robots {
  const base = process.env.NEXT_PUBLIC_APP_URL ?? 'https://shortsage.example.com';
  return { rules: [{ userAgent: '*', allow: '/', disallow: ['/dashboard', '/handrika', '/api/'] }], sitemap: `${base}/sitemap.xml` };
}

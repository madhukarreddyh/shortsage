import type { MetadataRoute } from 'next';

export default function sitemap(): MetadataRoute.Sitemap {
  const base = process.env.NEXT_PUBLIC_APP_URL ?? 'https://shortsage.example.com';
  const pages = ['', '/features', '/how-it-works', '/pricing', '/faq', '/contact', '/register', '/privacy', '/terms', '/refund', '/copyright'];
  return pages.map((p) => ({ url: `${base}${p || '/'}`, lastModified: new Date(), changeFrequency: 'weekly' as const, priority: p === '' ? 1 : 0.8 }));
}

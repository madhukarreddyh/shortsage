import type { Metadata } from 'next';

const SITE = process.env.NEXT_PUBLIC_APP_URL ?? 'https://shortsage.example.com';

export function pageMeta(opts: {
  title: string; description: string; path: string;
  keywords?: string[]; noindex?: boolean; ogType?: string;
}): Metadata {
  return {
    title: opts.title,
    description: opts.description,
    keywords: opts.keywords,
    metadataBase: new URL(SITE),
    alternates: { canonical: `${SITE}${opts.path}` },
    robots: opts.noindex ? { index: false, follow: false } : { index: true, follow: true },
    openGraph: {
      title: opts.title, description: opts.description, url: `${SITE}${opts.path}`,
      siteName: 'ShortSage', type: (opts.ogType as 'website' | 'article') ?? 'website',
      images: [{ url: '/og.png', width: 1200, height: 630, alt: 'ShortSage — Turn Long Videos Into Viral Shorts' }],
    },
    twitter: {
      card: 'summary_large_image', title: opts.title, description: opts.description,
      images: ['/og.png'],
    },
  };
}

export function jsonLd(data: Record<string, unknown>): string {
  return JSON.stringify(data);
}

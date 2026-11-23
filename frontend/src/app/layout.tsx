import type { Metadata } from 'next';
import './globals.css';
import SiteChrome from '@/components/SiteChrome';

export const metadata: Metadata = {
  metadataBase: new URL(process.env.NEXT_PUBLIC_APP_URL ?? 'https://shortsage.example.com'),
  // Transparent logo + favicon (no white box): /logo.png and
  // /favicon.png are transparent PNGs, so the mark sits cleanly on
  // dark and light backgrounds. The final designed logo should be
  // supplied as a transparent PNG from the start.
  icons: { icon: '/favicon.png', shortcut: '/favicon.ico', apple: '/favicon.png' },
  title: { default: 'Turn Long Videos Into Viral Shorts | ShortSage', template: '%s | ShortSage' },
  description: 'Let AI find your best moments, create vertical clips, add captions, and prepare your content for Shorts, Reels and TikTok in minutes.',
  openGraph: { siteName: 'ShortSage', type: 'website', images: [{ url: '/og.png', width: 1200, height: 630 }] },
  twitter: { card: 'summary_large_image' },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <SiteChrome>{children}</SiteChrome>
      </body>
    </html>
  );
}

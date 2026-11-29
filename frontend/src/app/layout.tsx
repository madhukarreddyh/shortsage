import type { Metadata, Viewport } from 'next';
import { Inter, Space_Grotesk } from 'next/font/google';
import './globals.css';
import SiteChrome from '@/components/SiteChrome';

// Mobile viewport: without width=device-width the phone browser
// lays the page out at a wide fallback width and the layout looks
// zoomed-out with content cut off on the left. This must stay.
export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
};

// Identity v2 type pairing: Space Grotesk for display/headings,
// Inter for body. Loaded via next/font (self-hosted at build time);
// the CSS falls back to system-ui if a font is unavailable.
const inter = Inter({ subsets: ['latin'], variable: '--font-inter', display: 'swap' });
const spaceGrotesk = Space_Grotesk({ subsets: ['latin'], variable: '--font-display', display: 'swap', weight: ['500', '600', '700'] });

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
    <html lang="en" suppressHydrationWarning className={`${inter.variable} ${spaceGrotesk.variable}`}>
      <head>
        {/* Apply the saved theme before first paint so the page never
            flashes dark when the user chose light (or vice versa).
            Default is dark: no class means dark. */}
        <script
          dangerouslySetInnerHTML={{
            __html: `(function(){try{var t=localStorage.getItem('shortsage-theme');if(t==='light'){document.documentElement.classList.add('light');}else{document.documentElement.classList.remove('light');}}catch(e){}})();`,
          }}
        />
      </head>
      <body className="flex min-h-screen flex-col">
        <SiteChrome>{children}</SiteChrome>
      </body>
    </html>
  );
}

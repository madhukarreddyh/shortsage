'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { Youtube, Instagram, Twitter, Facebook } from 'lucide-react';
import { fetchSocialLinks, fetchCustomPages, type SocialLinks, type CustomPageSummary } from '@/lib/api';

const SOCIALS: { key: keyof SocialLinks; label: string; icon: typeof Youtube }[] = [
  { key: 'youtube', label: 'YouTube', icon: Youtube },
  { key: 'instagram', label: 'Instagram', icon: Instagram },
  { key: 'twitter', label: 'Twitter', icon: Twitter },
  { key: 'facebook', label: 'Facebook', icon: Facebook },
];

export default function Footer() {
  const [links, setLinks] = useState<SocialLinks>({ youtube: '', instagram: '', twitter: '', facebook: '' });
  const [customPages, setCustomPages] = useState<CustomPageSummary[]>([]);
  useEffect(() => {
    let alive = true;
    fetchSocialLinks().then((l) => { if (alive) setLinks(l); }).catch(() => {});
    fetchCustomPages().then((p) => { if (alive) setCustomPages(p); }).catch(() => {});
    return () => { alive = false; };
  }, []);
  const cols: { title: string; links: { href: string; label: string }[] }[] = [
    { title: 'Product', links: [{ href: '/features', label: 'Features' }, { href: '/how-it-works', label: 'How it works' }, { href: '/pricing', label: 'Pricing' }, { href: '/faq', label: 'FAQ' }] },
    { title: 'Company', links: [{ href: '/contact', label: 'Contact' }, { href: '/dashboard', label: 'Dashboard' }, { href: '/login', label: 'Log in' }, { href: '/register', label: 'Register' }] },
    { title: 'Legal', links: [{ href: '/privacy', label: 'Privacy policy' }, { href: '/terms', label: 'Terms of service' }, { href: '/refund', label: 'Refund policy' }, { href: '/cookies', label: 'Cookie policy' }, { href: '/copyright', label: 'Copyright policy' }, { href: '/acceptable-use', label: 'Acceptable use' }, { href: '/data-deletion', label: 'Data deletion' }] },
  ];
  const shown = SOCIALS.filter((s) => links[s.key]);
  return (
    <footer className="border-t border-[var(--ss-line)] py-10">
      <div className="mx-auto grid max-w-6xl gap-8 px-4 md:grid-cols-4">
        <div>
          <p className="font-display flex items-center gap-2 text-lg font-semibold"><img src="/logo.png" alt="ShortSage logo" width={28} height={28} className="h-7 w-7 rounded-lg" />ShortSage</p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">Turn one long video into a wave of viral Shorts.</p>
          {shown.length > 0 && (
            <div className="mt-4 flex gap-3" aria-label="ShortSage on social media">
              {shown.map((s) => (
                <a key={s.key} href={links[s.key]} target="_blank" rel="noopener noreferrer" aria-label={`ShortSage on ${s.label}`} className="rounded-lg border border-[var(--ss-line)] p-2 text-[var(--ss-muted)] hover:text-[var(--ss-text)]">
                  <s.icon size={18} />
                </a>
              ))}
            </div>
          )}
        </div>
        {cols.map((c) => (
          <div key={c.title}>
            <p className="font-semibold">{c.title}</p>
            <ul className="mt-3 space-y-2 text-sm text-[var(--ss-muted)]">
              {c.links.map((l) => (<li key={l.href}><Link href={l.href} className="hover:text-[var(--ss-text)]">{l.label}</Link></li>))}
              {c.title === 'Legal' && customPages.map((p) => (
                <li key={p.slug}><Link href={`/${p.slug}`} className="hover:text-[var(--ss-text)]">{p.title}</Link></li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      <p className="mx-auto mt-8 max-w-6xl px-4 text-xs text-[var(--ss-faint)]">© {new Date().getFullYear()} ShortSage. All rights reserved. Videos are stored only for the retention period of your plan, then deleted automatically.</p>
    </footer>
  );
}

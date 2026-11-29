'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { Menu, X } from 'lucide-react';
import LanguageSwitcher from './LanguageSwitcher';
import NotificationBell from './NotificationBell';
import SignOutButton from './SignOutButton';
import ThemeToggle from './ThemeToggle';
import { getLang, t, type Lang } from '@/lib/i18n';
import { getSessionUser, isSignedIn } from '@/lib/auth';

/** Site header (new studio design): logo, main links, theme toggle,
 *  language switcher, notification bell, Dashboard label, user
 *  email and Log out. Shared site-wide — the dashboard design's
 *  header IS the site header.
 *
 *  Phone: the header keeps only logo, theme toggle and a hamburger
 *  (the language switcher, Start button and Log out move into the
 *  menu, so nothing overflows at 360px). The menu lists the public
 *  pages — Features, How it works, Pricing, FAQ, Developers — plus
 *  Log in / Start Creating Free when signed out, Dashboard / Log
 *  out when signed in. Desktop nav is unchanged. */
export default function Nav() {
  const [lang, setLang] = useState<Lang>('en');
  const [signedIn, setSignedIn] = useState(false);
  const [userEmail, setUserEmail] = useState('');
  const [menuOpen, setMenuOpen] = useState(false);
  useEffect(() => {
    setLang(getLang());
    const h = (e: Event) => setLang((e as CustomEvent<Lang>).detail);
    window.addEventListener('shortsage-lang', h as EventListener);
    const refreshAuth = () => {
      setSignedIn(isSignedIn());
      setUserEmail(getSessionUser()?.email ?? '');
    };
    refreshAuth();
    window.addEventListener('shortsage-auth', refreshAuth);
    return () => {
      window.removeEventListener('shortsage-lang', h as EventListener);
      window.removeEventListener('shortsage-auth', refreshAuth);
    };
  }, []);
  const links = [
    { href: '/features', label: t(lang, 'nav_features') },
    { href: '/how-it-works', label: t(lang, 'nav_how') },
    { href: '/pricing', label: t(lang, 'nav_pricing') },
    { href: '/faq', label: t(lang, 'nav_faq') },
    { href: '/contact', label: t(lang, 'nav_contact') },
  ];
  // Mobile menu links (the desktop nav above is unchanged): the
  // public pages, with Developers in place of Contact.
  const mobileLinks = [
    { href: '/features', label: t(lang, 'nav_features') },
    { href: '/how-it-works', label: t(lang, 'nav_how') },
    { href: '/pricing', label: t(lang, 'nav_pricing') },
    { href: '/faq', label: t(lang, 'nav_faq') },
    { href: '/developers', label: t(lang, 'nav_developers') },
  ];
  return (
    <header className="sticky top-0 z-50 border-b border-[var(--ss-line)] bg-[var(--ss-sidebar)]/90 px-4 py-3 backdrop-blur-md sm:px-6">
      <div className="mx-auto flex max-w-[1720px] items-center justify-between gap-4 sm:gap-6">
        <div className="flex min-w-0 items-center gap-8">
          <Link href="/" className="group flex shrink-0 items-center gap-2.5" onClick={() => setMenuOpen(false)}>
            <img src="/logo.png" alt="ShortSage logo" width={32} height={32} className="h-8 w-8 rounded-lg transition-transform duration-200 group-hover:scale-105" />
            <span className="text-lg font-bold tracking-tight text-[var(--ss-text)]">ShortSage</span>
          </Link>
          <nav className="hidden items-center gap-6 text-sm font-medium text-[var(--ss-muted)] lg:flex" aria-label="Main">
            {links.map((l) => (<Link key={l.href} href={l.href} className="transition-colors duration-150 hover:text-[var(--ss-text)]">{l.label}</Link>))}
          </nav>
        </div>
        <div className="flex shrink-0 items-center gap-2 sm:gap-4">
          <ThemeToggle />
          <span className="hidden sm:inline-flex"><LanguageSwitcher onChange={setLang} /></span>
          {signedIn ? (
            <>
              <NotificationBell />
              <div className="hidden h-4 w-px bg-[var(--ss-line-strong)] sm:block" aria-hidden />
              <span className="hidden font-medium text-[var(--ss-text)] sm:inline-block"><Link href="/dashboard">Dashboard</Link></span>
              <span className="hidden max-w-44 truncate font-mono text-xs text-[var(--ss-muted)] md:inline-block" title={userEmail}>{userEmail}</span>
              <span className="hidden sm:inline-flex">
                <SignOutButton className="rounded-lg bg-[var(--ss-accent)] px-3 py-1.5 text-xs font-semibold tracking-wide text-black shadow-sm transition-all hover:bg-[var(--ss-accent-deep)]" />
              </span>
            </>
          ) : (
            <>
              <span className="hidden sm:block"><Link href="/login" className="btn-quiet">{t(lang, 'login')}</Link></span>
              <span className="hidden sm:inline-flex"><Link href="/register" className="btn-brand text-sm">{t(lang, 'start')}</Link></span>
            </>
          )}
          <button
            type="button"
            className="inline-flex h-10 w-10 items-center justify-center rounded-lg border border-[var(--ss-line-strong)] text-[var(--ss-muted)] hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)] lg:hidden"
            aria-label={menuOpen ? 'Close menu' : 'Open menu'}
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((v) => !v)}
          >
            {menuOpen ? <X size={20} aria-hidden="true" /> : <Menu size={20} aria-hidden="true" />}
          </button>
        </div>
      </div>
      {menuOpen && (
        <nav className="border-t border-[var(--ss-line)] pb-3 pt-2 lg:hidden" aria-label="Mobile menu">
          {mobileLinks.map((l) => (
            <Link
              key={l.href}
              href={l.href}
              onClick={() => setMenuOpen(false)}
              className="block rounded-lg px-3 py-2.5 text-[15px] font-medium text-[var(--ss-text)] hover:bg-[var(--ss-raised)]"
            >
              {l.label}
            </Link>
          ))}
          <div className="mt-2 border-t border-[var(--ss-line)] pt-3">
            <div className="px-3 pb-3 sm:hidden">
              <LanguageSwitcher onChange={setLang} />
            </div>
            {signedIn ? (
              <div className="space-y-2 px-1">
                <Link href="/dashboard" onClick={() => setMenuOpen(false)} className="btn-brand w-full text-sm">Dashboard</Link>
                <SignOutButton className="btn-outline w-full text-sm" />
              </div>
            ) : (
              <div className="space-y-2 px-1">
                <Link href="/login" onClick={() => setMenuOpen(false)} className="btn-outline w-full text-sm">{t(lang, 'login')}</Link>
                <Link href="/register" onClick={() => setMenuOpen(false)} className="btn-brand w-full text-sm">{t(lang, 'start')}</Link>
              </div>
            )}
          </div>
        </nav>
      )}
    </header>
  );
}

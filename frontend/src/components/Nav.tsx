'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import LanguageSwitcher from './LanguageSwitcher';
import NotificationBell from './NotificationBell';
import SignOutButton from './SignOutButton';
import ThemeToggle from './ThemeToggle';
import { getLang, t, type Lang } from '@/lib/i18n';
import { getSessionUser, isSignedIn } from '@/lib/auth';

/** Site header (new studio design): logo, main links, theme toggle,
 *  language switcher, notification bell, Dashboard label, user
 *  email and Log out. Shared site-wide — the dashboard design's
 *  header IS the site header. */
export default function Nav() {
  const [lang, setLang] = useState<Lang>('en');
  const [signedIn, setSignedIn] = useState(false);
  const [userEmail, setUserEmail] = useState('');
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
  return (
    <header className="sticky top-0 z-50 border-b border-[var(--ss-line)] bg-[var(--ss-sidebar)]/90 px-6 py-3 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1720px] items-center justify-between gap-6">
        <div className="flex items-center gap-8">
          <Link href="/" className="group flex items-center gap-2.5">
            <img src="/logo.png" alt="ShortSage logo" width={32} height={32} className="h-8 w-8 rounded-lg transition-transform duration-200 group-hover:scale-105" />
            <span className="text-lg font-bold tracking-tight text-[var(--ss-text)]">ShortSage</span>
          </Link>
          <nav className="hidden items-center gap-6 text-sm font-medium text-[var(--ss-muted)] lg:flex" aria-label="Main">
            {links.map((l) => (<Link key={l.href} href={l.href} className="transition-colors duration-150 hover:text-[var(--ss-text)]">{l.label}</Link>))}
          </nav>
        </div>
        <div className="flex items-center gap-4 text-sm">
          <ThemeToggle />
          <LanguageSwitcher onChange={setLang} />
          {signedIn ? (
            <>
              <NotificationBell />
              <div className="h-4 w-px bg-[var(--ss-line-strong)]" aria-hidden />
              <span className="hidden font-medium text-[var(--ss-text)] sm:inline-block"><Link href="/dashboard">Dashboard</Link></span>
              <span className="hidden max-w-44 truncate font-mono text-xs text-[var(--ss-muted)] md:inline-block" title={userEmail}>{userEmail}</span>
              <SignOutButton className="rounded-lg bg-[var(--ss-accent)] px-3 py-1.5 text-xs font-semibold tracking-wide text-black shadow-sm transition-all hover:bg-[var(--ss-accent-deep)]" />
            </>
          ) : (
            <>
              <span className="hidden sm:block"><Link href="/login" className="btn-quiet">{t(lang, 'login')}</Link></span>
              <Link href="/register" className="btn-brand text-sm">{t(lang, 'start')}</Link>
            </>
          )}
        </div>
      </div>
      <nav className="flex gap-4 overflow-x-auto px-4 pb-2 text-sm text-[var(--ss-muted)] md:hidden" aria-label="Main mobile">
        {links.map((l) => (<Link key={l.href} href={l.href} className="whitespace-nowrap hover:text-[var(--ss-text)]">{l.label}</Link>))}
      </nav>
    </header>
  );
}

'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import LanguageSwitcher from './LanguageSwitcher';
import NotificationBell from './NotificationBell';
import SignOutButton from './SignOutButton';
import ThemeToggle from './ThemeToggle';
import { getLang, t, type Lang } from '@/lib/i18n';
import { getSessionUser, isSignedIn } from '@/lib/auth';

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
    <header className="sticky top-0 z-40 border-b border-[var(--ss-line)] bg-[var(--ss-canvas)]/90 backdrop-blur">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-3">
        <Link href="/" className="flex items-center gap-2 section-title">
          <img src="/logo.png" alt="ShortSage logo" width={36} height={36} className="h-9 w-9 rounded-xl" />
          <span className="hidden sm:inline">ShortSage</span>
        </Link>
        <nav className="hidden items-center gap-6 text-sm text-[var(--ss-muted)] md:flex" aria-label="Main">
          {links.map((l) => (<Link key={l.href} href={l.href} className="hover:text-[var(--ss-text)]">{l.label}</Link>))}
        </nav>
        <div className="flex items-center gap-2">
          <ThemeToggle />
          <LanguageSwitcher onChange={setLang} />
          {signedIn ? (
            <>
              <NotificationBell />
              <span className="hidden sm:block"><Link href="/dashboard" className="btn-quiet">Dashboard</Link></span>
              <span className="hidden max-w-44 truncate text-xs text-[var(--ss-faint)] lg:block" title={userEmail}>{userEmail}</span>
              <SignOutButton className="btn-brand text-sm" />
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

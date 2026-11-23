'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import LanguageSwitcher from './LanguageSwitcher';
import NotificationBell from './NotificationBell';
import SignOutButton from './SignOutButton';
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
    <header className="sticky top-0 z-40 border-b border-[#23233a] bg-[#0b0b12]/90 backdrop-blur">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-3">
        <Link href="/" className="flex items-center gap-2 text-xl font-bold">
          <img src="/logo.png" alt="ShortSage logo" width={36} height={36} className="h-9 w-9 rounded-xl" />
          ShortSage
        </Link>
        <nav className="hidden items-center gap-6 text-sm text-gray-300 md:flex" aria-label="Main">
          {links.map((l) => (<Link key={l.href} href={l.href} className="hover:text-white">{l.label}</Link>))}
        </nav>
        <div className="flex items-center gap-2">
          <LanguageSwitcher onChange={setLang} />
          {signedIn ? (
            <>
              <NotificationBell />
              <Link href="/dashboard" className="hidden rounded-full px-3 py-2 text-sm font-semibold sm:block">Dashboard</Link>
              <span className="hidden max-w-44 truncate text-xs text-gray-400 lg:block" title={userEmail}>{userEmail}</span>
              <SignOutButton className="btn-primary !px-4 !py-2 text-sm" />
            </>
          ) : (
            <>
              <Link href="/login" className="hidden rounded-full px-3 py-2 text-sm font-semibold sm:block">{t(lang, 'login')}</Link>
              <Link href="/register" className="btn-primary !px-4 !py-2 text-sm">{t(lang, 'start')}</Link>
            </>
          )}
        </div>
      </div>
      <nav className="flex gap-4 overflow-x-auto px-4 pb-2 text-sm text-gray-300 md:hidden" aria-label="Main mobile">
        {links.map((l) => (<Link key={l.href} href={l.href} className="whitespace-nowrap hover:text-white">{l.label}</Link>))}
      </nav>
    </header>
  );
}

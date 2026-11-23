'use client';
import { useEffect, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import {
  LayoutDashboard, CreditCard, Stamp, Captions, RectangleHorizontal,
  FileText, Share2, Sparkles, Users, Wrench, ShieldAlert, ShieldCheck,
  Menu, X, LogOut, Globe, Search, Music2, Wallet, Receipt, Flag, History,
  Bell, BellRing, FlaskConical, ScrollText, HardDrive,
} from 'lucide-react';
import { getAdminSession, clearAdminSession } from '@/lib/api';
import AdminNotificationBell from './AdminNotificationBell';

export type AdminNavKey =
  | 'dashboard' | 'plans' | 'watermark' | 'captions' | 'ratios' | 'pages'
  | 'social' | 'ai' | 'tiktok' | 'referrals' | 'maintenance' | 'emergency' | 'anticheat' | 'security'
  | 'credits' | 'payments' | 'flags' | 'versions' | 'notifications' | 'beta' | 'audit' | 'alerts' | 'live-watch' | 'users' | 'storage';

const NAV: { section: string; items: { key: AdminNavKey; href: string; label: string; icon: ReactNode }[] }[] = [
  {
    section: 'Overview',
    items: [
      { key: 'dashboard', href: '/handrika', label: 'Dashboard', icon: <LayoutDashboard size={18} /> },
    ],
  },
  {
    section: 'Plans & content',
    items: [
      { key: 'plans', href: '/handrika/plans', label: 'Plans & Email', icon: <CreditCard size={18} /> },
      { key: 'watermark', href: '/handrika/watermark', label: 'Watermark', icon: <Stamp size={18} /> },
      { key: 'captions', href: '/handrika/captions/languages', label: 'Caption languages', icon: <Captions size={18} /> },
      { key: 'ratios', href: '/handrika/ratios', label: 'Video ratios', icon: <RectangleHorizontal size={18} /> },
      { key: 'pages', href: '/handrika/pages', label: 'Pages (add / delete)', icon: <FileText size={18} /> },
      { key: 'storage', href: '/handrika/storage', label: 'Storage', icon: <HardDrive size={18} /> },
      { key: 'versions', href: '/handrika/versions', label: 'Versions & rollback', icon: <History size={18} /> },
    ],
  },
  {
    section: 'Billing & payments',
    items: [
      { key: 'credits', href: '/handrika/credits', label: 'User credits', icon: <Wallet size={18} /> },
      { key: 'payments', href: '/handrika/payments', label: 'Payments', icon: <Receipt size={18} /> },
    ],
  },
  {
    section: 'Publishing & AI',
    items: [
      { key: 'social', href: '/handrika/social', label: 'Footer social links', icon: <Share2 size={18} /> },
      { key: 'ai', href: '/handrika/ai', label: 'AI highlights (Gemini + free OpenRouter fallback)', icon: <Sparkles size={18} /> },
      { key: 'tiktok', href: '/handrika/publish/tiktok', label: 'TikTok publishing', icon: <Music2 size={18} /> },
    ],
  },
  {
    section: 'Users & safety',
    items: [
      { key: 'users', href: '/handrika/users', label: 'Users', icon: <Users size={18} /> },
      { key: 'referrals', href: '/handrika/referrals', label: 'Referrals & Devices', icon: <Users size={18} /> },
      { key: 'maintenance', href: '/handrika/maintenance', label: 'Maintenance mode', icon: <Wrench size={18} /> },
      { key: 'emergency', href: '/handrika/emergency', label: 'Emergency lockdown & alarm', icon: <ShieldAlert size={18} /> },
      { key: 'anticheat', href: '/handrika/anticheat', label: 'Anti-cheat', icon: <ShieldCheck size={18} /> },
      { key: 'flags', href: '/handrika/flags', label: 'Feature flags', icon: <Flag size={18} /> },
      { key: 'security', href: '/handrika/security', label: 'Bot protection (Cloudflare Turnstile)', icon: <ShieldCheck size={18} /> },
      { key: 'alerts', href: '/handrika/alerts', label: 'Webhook alerts (out-of-band)', icon: <BellRing size={18} /> },
      { key: 'notifications', href: '/handrika/notifications', label: 'Notifications', icon: <Bell size={18} /> },
      { key: 'beta', href: '/handrika/beta-features', label: 'Beta features (early access)', icon: <FlaskConical size={18} /> },
      { key: 'live-watch', href: '/handrika/live-watch', label: 'Live Watch', icon: <FlaskConical size={18} /> },
      { key: 'audit', href: '/handrika/audit', label: 'Audit log', icon: <ScrollText size={18} /> },
    ],
  },
];

/** Shared admin shell: persistent sidebar + top bar for every admin
 *  page. Session check + logout work exactly as before (session
 *  token in sessionStorage, redirect to /handrika/login when absent). */
export default function AdminShell({
  active, title, description, children,
}: {
  active: AdminNavKey;
  title: string;
  description?: string;
  children: ReactNode;
}) {
  const router = useRouter();
  const [email, setEmail] = useState<string | null>(null);
  const [checked, setChecked] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [query, setQuery] = useState('');

  // Top-bar search filters the sidebar nav (Stitch "Search or quick command").
  const q = query.trim().toLowerCase();
  const visibleNav = q
    ? NAV.map((group) => ({
        ...group,
        items: group.items.filter((item) => item.label.toLowerCase().includes(q)),
      })).filter((group) => group.items.length > 0)
    : NAV;

  useEffect(() => {
    const session = getAdminSession();
    if (!session) {
      router.replace('/handrika/login');
      return;
    }
    setEmail(session.email);
    setChecked(true);
  }, [router]);

  function logOut() {
    clearAdminSession();
    router.replace('/handrika/login');
  }

  if (!checked) {
    return (
      <div className="admin-theme flex min-h-screen items-center justify-center bg-[#090A0F] px-4">
        <p className="text-[#94A3B8]">Checking admin sign-in…</p>
      </div>
    );
  }

  const nav = (
    <>
      <div className="flex items-center gap-3 px-5 pb-5 pt-5">
        <img src="/logo.png" alt="ShortSage logo" width={36} height={36} className="h-9 w-9 rounded-xl" />
        <div className="min-w-0">
          <p className="truncate text-base font-bold leading-tight text-[#F8FAFC]">ShortSage</p>
          <span className="mt-0.5 inline-block rounded-full border border-[#7C3AED]/40 bg-[#7C3AED]/20 px-2 py-px text-[11px] font-semibold text-[#A78BFA]">Admin</span>
        </div>
      </div>
      <nav className="flex-1 space-y-6 overflow-y-auto px-3 pb-4">
        {visibleNav.map((group) => (
          <div key={group.section}>
            <p className="px-3 pb-2 text-[11px] font-semibold uppercase tracking-wider text-[#64748B]">{group.section}</p>
            <ul className="space-y-0.5">
              {group.items.map((item) => {
                const isActive = item.key === active;
                return (
                  <li key={item.key}>
                    <Link
                      href={item.href}
                      onClick={() => setMobileOpen(false)}
                      aria-current={isActive ? 'page' : undefined}
                      className={`flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition ${
                        isActive
                          ? 'bg-[#7C3AED]/15 font-semibold text-[#EDE0FF]'
                          : 'text-[#94A3B8] hover:bg-[#181B26] hover:text-[#F8FAFC]'
                      }`}
                    >
                      <span className={isActive ? 'text-[#A78BFA]' : 'text-[#64748B]'}>{item.icon}</span>
                      <span className="min-w-0 leading-snug">{item.label}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
        {visibleNav.length === 0 && (
          <p className="px-3 text-sm text-[#64748B]">No tools match “{query.trim()}”.</p>
        )}
      </nav>
      <div className="border-t border-[#262B3D] px-5 py-4">
        <a href="/" className="flex items-center gap-2 text-sm text-[#94A3B8] hover:text-[#F8FAFC]">
          <Globe size={16} /> View public site
        </a>
        <p className="mt-3 truncate text-xs text-[#64748B]" title={email ?? ''}>{email}</p>
        <button onClick={logOut} className="mt-2 flex items-center gap-2 text-sm font-semibold text-[#E3E1E9] hover:text-white">
          <LogOut size={16} /> Log out
        </button>
      </div>
    </>
  );

  return (
    <div className="admin-theme min-h-screen bg-[#090A0F] text-[#F8FAFC]">
      {/* One sidebar for both: always visible on desktop, slides in on mobile. */}
      {mobileOpen && (
        <div className="fixed inset-0 z-30 bg-black/60 lg:hidden" onClick={() => setMobileOpen(false)} aria-hidden="true" />
      )}
      <aside
        className={`fixed inset-y-0 left-0 z-40 flex w-64 flex-col border-r border-[#262B3D] bg-[#0F1117] transition-transform lg:translate-x-0 ${
          mobileOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        <div className="flex justify-end px-3 pt-3 lg:hidden">
          <button onClick={() => setMobileOpen(false)} aria-label="Close menu" className="rounded-lg p-2 text-[#94A3B8] hover:bg-[#181B26] hover:text-white">
            <X size={20} />
          </button>
        </div>
        {nav}
      </aside>

      <div className="lg:pl-64">
        <header className="sticky top-0 z-20 border-b border-[#262B3D] bg-[#090A0F]/90 backdrop-blur">
          <div className="flex items-center gap-3 px-4 py-3 sm:px-6 lg:px-8">
            <button
              onClick={() => setMobileOpen(true)}
              aria-label="Open menu"
              className="rounded-lg p-2 text-[#E3E1E9] hover:bg-[#181B26] lg:hidden"
            >
              <Menu size={20} />
            </button>
            <div className="min-w-0 flex-1">
              <h1 className="truncate text-xl font-bold tracking-tight text-[#F8FAFC]">{title}</h1>
              {description && <p className="mt-0.5 hidden truncate text-sm text-[#94A3B8] sm:block">{description}</p>}
            </div>
            <label className="relative hidden w-72 items-center md:flex">
              <span className="sr-only">Search admin tools</span>
              <Search size={16} className="pointer-events-none absolute left-3 text-[#64748B]" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search or quick command…"
                className="input w-full !py-2 pl-9 pr-12 text-sm"
              />
              <kbd className="pointer-events-none absolute right-3 rounded border border-[#262B3D] bg-[#181B26] px-1.5 py-0.5 text-[10px] font-semibold text-[#94A3B8]">⌘K</kbd>
            </label>
            <span className="hidden max-w-[220px] truncate rounded-full border border-[#262B3D] bg-[#0F1117] px-3 py-1.5 text-xs text-[#E3E1E9] md:inline-block" title={email ?? ''}>
              {email}
            </span>
            <AdminNotificationBell />
            <button onClick={logOut} className="btn-ghost shrink-0 px-3 py-1.5 text-sm">Log out</button>
          </div>
        </header>
        <main className="px-4 py-6 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-6xl">{children}</div>
        </main>
      </div>
    </div>
  );
}

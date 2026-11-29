'use client';
import { useEffect, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import {
  LayoutDashboard, CreditCard, Stamp, Captions, RectangleHorizontal,
  FileText, Share2, Sparkles, Users, Wrench, ShieldCheck,
  Menu, X, LogOut, Globe, Search, Music2, Wallet, Receipt, Flag, History,
  Bell, BellRing, FlaskConical, ScrollText, HardDrive, Mail, Tag, Coins, Gauge,
  Crop, Languages, Film, Mic, MessageSquare, RotateCcw, Activity, Clock, CalendarDays, MessagesSquare, Clapperboard,
} from 'lucide-react';
import { adminMe, adminLogout } from '@/lib/api';
import AdminNotificationBell from './AdminNotificationBell';
import ThemeToggle from './ThemeToggle';

export type AdminNavKey =
  | 'dashboard' | 'plans' | 'watermark' | 'captions' | 'ratios' | 'pages'
  | 'social' | 'ai' | 'tiktok' | 'publish' | 'referrals' | 'maintenance' | 'anticheat' | 'security'
  | 'credits' | 'payments' | 'topups' | 'flags' | 'versions' | 'backups' | 'releases' | 'notifications' | 'beta' | 'audit' | 'alerts' | 'live-watch' | 'users' | 'workspaces' | 'storage' | 'contact' | 'support' | 'offers' | 'safety' | 'cost-test' | 'connections' | 'reframe' | 'translation' | 'broll' | 'scribe' | 'public-api' | 'activity'
  | 'staff' | 'staff-roles' | 'staff-teams' | 'staff-kyc' | 'staff-attendance' | 'staff-leave' | 'staff-reports' | 'staff-activities' | 'staff-complaints' | 'staff-salary' | 'staff-settings' | 'support-chat' | 'security-reports' | 'showcase';

const NAV: { section: string; items: { key: AdminNavKey; href: string; label: string; icon: ReactNode }[] }[] = [
  {
    section: 'Overview',
    items: [
      { key: 'dashboard', href: '/handrika', label: 'Dashboard', icon: <LayoutDashboard size={18} /> },
      { key: 'activity', href: '/handrika/activity', label: 'Live activity', icon: <Activity size={18} /> },
    ],
  },
  {
    section: 'Plans & content',
    items: [
      { key: 'plans', href: '/handrika/plans', label: 'Plans & Email', icon: <CreditCard size={18} /> },
      { key: 'offers', href: '/handrika/offers', label: 'Offers', icon: <Tag size={18} /> },
      { key: 'contact', href: '/handrika/contact', label: 'Contact messages', icon: <Mail size={18} /> },
      { key: 'support', href: '/handrika/support', label: 'Support tickets', icon: <MessageSquare size={18} /> },
      { key: 'watermark', href: '/handrika/watermark', label: 'Watermark', icon: <Stamp size={18} /> },
      { key: 'captions', href: '/handrika/captions/languages', label: 'Caption languages', icon: <Captions size={18} /> },
      { key: 'ratios', href: '/handrika/ratios', label: 'Video ratios', icon: <RectangleHorizontal size={18} /> },
      { key: 'pages', href: '/handrika/pages', label: 'Pages', icon: <FileText size={18} /> },
      { key: 'showcase', href: '/handrika/showcase', label: 'Showcase', icon: <Clapperboard size={18} /> },
      { key: 'storage', href: '/handrika/storage', label: 'Storage', icon: <HardDrive size={18} /> },
      { key: 'backups', href: '/handrika/backups', label: 'Backups', icon: <History size={18} /> },
      { key: 'versions', href: '/handrika/versions', label: 'Versions & rollback', icon: <History size={18} /> },
      { key: 'releases', href: '/handrika/releases', label: 'Releases & rollback', icon: <RotateCcw size={18} /> },
    ],
  },
  {
    section: 'Billing & payments',
    items: [
      { key: 'credits', href: '/handrika/credits', label: 'User credits', icon: <Wallet size={18} /> },
      { key: 'payments', href: '/handrika/payments', label: 'Payments', icon: <Receipt size={18} /> },
      { key: 'topups', href: '/handrika/topups', label: 'Top-up packs & report', icon: <Coins size={18} /> },
      { key: 'cost-test', href: '/handrika/cost-test', label: 'Cost test', icon: <Gauge size={18} /> },
    ],
  },
  {
    section: 'Publishing & AI',
    items: [
      { key: 'connections', href: '/handrika/connections', label: 'Connected accounts', icon: <Share2 size={18} /> },
      { key: 'reframe', href: '/handrika/reframe', label: 'Smart reframe accuracy', icon: <Crop size={18} /> },
      { key: 'translation', href: '/handrika/translation', label: 'Caption translation', icon: <Languages size={18} /> },
      { key: 'broll', href: '/handrika/broll', label: 'Stock B-roll', icon: <Film size={18} /> },
      { key: 'social', href: '/handrika/social', label: 'Footer social links', icon: <Share2 size={18} /> },
      { key: 'ai', href: '/handrika/ai', label: 'AI highlights', icon: <Sparkles size={18} /> },
      { key: 'scribe', href: '/handrika/scribe', label: 'Speech-to-text (Scribe)', icon: <Mic size={18} /> },
      { key: 'tiktok', href: '/handrika/publish/tiktok', label: 'TikTok publishing', icon: <Music2 size={18} /> },
      { key: 'publish', href: '/handrika/publish', label: 'Publishing overview', icon: <Share2 size={18} /> },
    ],
  },
  {
    section: 'Users & safety',
    items: [
      { key: 'users', href: '/handrika/users', label: 'Users', icon: <Users size={18} /> },
      { key: 'workspaces', href: '/handrika/workspaces', label: 'Workspaces', icon: <Users size={18} /> },
      { key: 'safety', href: '/handrika/safety', label: 'Safety and Abuse', icon: <ShieldCheck size={18} /> },
      { key: 'referrals', href: '/handrika/referrals', label: 'Referrals & Devices', icon: <Users size={18} /> },
      { key: 'maintenance', href: '/handrika/maintenance', label: 'Maintenance mode', icon: <Wrench size={18} /> },
      { key: 'anticheat', href: '/handrika/anticheat', label: 'Anti-cheat', icon: <ShieldCheck size={18} /> },
      { key: 'flags', href: '/handrika/flags', label: 'Feature flags', icon: <Flag size={18} /> },
      { key: 'public-api', href: '/handrika/public-api', label: 'Public API', icon: <Globe size={18} /> },
      { key: 'security', href: '/handrika/security', label: 'Bot protection', icon: <ShieldCheck size={18} /> },
      { key: 'security-reports', href: '/handrika/security-reports', label: 'Security reports', icon: <ShieldCheck size={18} /> },
      { key: 'alerts', href: '/handrika/alerts', label: 'Webhook alerts', icon: <BellRing size={18} /> },
      { key: 'notifications', href: '/handrika/notifications', label: 'Notifications', icon: <Bell size={18} /> },
      { key: 'beta', href: '/handrika/beta-features', label: 'Beta features', icon: <FlaskConical size={18} /> },
      { key: 'live-watch', href: '/handrika/live-watch', label: 'Live Watch', icon: <FlaskConical size={18} /> },
      { key: 'audit', href: '/handrika/audit', label: 'Audit log', icon: <ScrollText size={18} /> },
    ],
  },
  {
    section: 'Staff & support',
    items: [
      { key: 'staff', href: '/handrika/staff', label: 'Staff members', icon: <Users size={18} /> },
      { key: 'staff-roles', href: '/handrika/staff/roles', label: 'Staff roles', icon: <ShieldCheck size={18} /> },
      { key: 'staff-teams', href: '/handrika/staff/teams', label: 'Staff teams', icon: <Users size={18} /> },
      { key: 'staff-kyc', href: '/handrika/staff/kyc', label: 'Staff verification (KYC)', icon: <ShieldCheck size={18} /> },
      { key: 'staff-attendance', href: '/handrika/staff/attendance', label: 'Staff attendance', icon: <Clock size={18} /> },
      { key: 'staff-leave', href: '/handrika/staff/leave', label: 'Staff leave', icon: <CalendarDays size={18} /> },
      { key: 'staff-reports', href: '/handrika/staff/reports', label: 'Staff reports', icon: <FileText size={18} /> },
      { key: 'staff-activities', href: '/handrika/staff/activities', label: 'Staff activities', icon: <ScrollText size={18} /> },
      { key: 'staff-complaints', href: '/handrika/staff/complaints', label: 'Staff complaints', icon: <MessageSquare size={18} /> },
      { key: 'staff-salary', href: '/handrika/staff/salary', label: 'Staff salary', icon: <Wallet size={18} /> },
      { key: 'staff-settings', href: '/handrika/staff/settings', label: 'Staff settings', icon: <Wrench size={18} /> },
      { key: 'support-chat', href: '/handrika/support-chat', label: 'Live chat inbox', icon: <MessagesSquare size={18} /> },
    ],
  },
];

/** Shared admin shell: persistent sidebar + top bar for every admin
 *  page. Sign-in is a cookie set at /handrika/login; the shell checks
 *  it with /api/admin/me and redirects to /handrika/login when absent. */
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
    let cancelled = false;
    adminMe().then((me) => {
      if (cancelled) return;
      setEmail(me.email);
      setChecked(true);
    }).catch(() => {
      if (!cancelled) router.replace('/handrika/login');
    });
    return () => { cancelled = true; };
  }, [router]);

  async function logOut() {
    await adminLogout();
    router.replace('/handrika/login');
  }

  if (!checked) {
    return (
      <div className="admin-theme flex min-h-screen items-center justify-center bg-[var(--ss-canvas)] px-4">
        <p className="text-[var(--ss-muted)]">Checking admin sign-in…</p>
      </div>
    );
  }

  const nav = (
    <>
      <div className="flex items-center gap-3 px-5 pb-5 pt-5">
        <img src="/logo.png" alt="ShortSage logo" width={36} height={36} className="h-9 w-9 rounded-xl" />
        <div className="min-w-0">
          <p className="truncate text-base font-bold leading-tight text-[var(--ss-text)]">ShortSage</p>
          <span className="chip chip-brand mt-0.5">Admin</span>
        </div>
      </div>
      <nav className="flex-1 space-y-6 overflow-y-auto px-3 pb-4">
        {visibleNav.map((group) => (
          <div key={group.section}>
            <p className="eyebrow px-3 pb-2">{group.section}</p>
            <ul className="space-y-0.5">
              {group.items.map((item) => {
                const isActive = item.key === active;
                return (
                  <li key={item.key}>
                    <Link
                      href={item.href}
                      onClick={() => setMobileOpen(false)}
                      aria-current={isActive ? 'page' : undefined}
                      className={isActive ? 'nav-item nav-item-active' : 'nav-item'}
                    >
                      <span className={isActive ? 'text-[var(--ss-accent-text)]' : 'text-[var(--ss-faint)]'}>{item.icon}</span>
                      <span className="min-w-0 leading-snug">{item.label}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
        {visibleNav.length === 0 && (
          <p className="px-3 text-sm text-[var(--ss-faint)]">No tools match “{query.trim()}”.</p>
        )}
      </nav>
      <div className="border-t border-[var(--ss-line)] px-5 py-4">
        <a href="/" className="flex items-center gap-2 text-sm text-[var(--ss-muted)] hover:text-[var(--ss-text)]">
          <Globe size={16} /> View public site
        </a>
        <p className="mt-3 truncate text-xs text-[var(--ss-faint)]" title={email ?? ''}>{email}</p>
        <button onClick={logOut} className="mt-2 flex items-center gap-2 text-sm font-semibold text-[var(--ss-text)] hover:text-[var(--ss-text)]">
          <LogOut size={16} /> Log out
        </button>
      </div>
    </>
  );

  return (
    <div className="admin-theme min-h-screen bg-[var(--ss-canvas)] text-[var(--ss-text)]">
      {/* One sidebar for both: always visible on desktop, slides in on mobile. */}
      {mobileOpen && (
        <div className="fixed inset-0 z-30 bg-black/60 lg:hidden" onClick={() => setMobileOpen(false)} aria-hidden="true" />
      )}
      <aside
        className={`fixed inset-y-0 left-0 z-40 flex w-64 flex-col border-r border-[var(--ss-line)] bg-[var(--ss-surface)] transition-transform lg:translate-x-0 ${
          mobileOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        <div className="flex justify-end px-3 pt-3 lg:hidden">
          <button onClick={() => setMobileOpen(false)} aria-label="Close menu" className="rounded-lg p-2 text-[var(--ss-muted)] hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)]">
            <X size={20} />
          </button>
        </div>
        {nav}
      </aside>

      <div className="lg:pl-64">
        <header className="sticky top-0 z-20 border-b border-[var(--ss-line)] bg-[var(--ss-canvas)]/90 backdrop-blur">
          <div className="flex items-center gap-3 px-4 py-3 sm:px-6 lg:px-8">
            <button
              onClick={() => setMobileOpen(true)}
              aria-label="Open menu"
              className="rounded-lg p-2 text-[var(--ss-text)] hover:bg-[var(--ss-raised)] lg:hidden"
            >
              <Menu size={20} />
            </button>
            <div className="min-w-0 flex-1">
              <h1 className="font-display truncate text-xl font-semibold tracking-tight text-[var(--ss-text)]">{title}</h1>
              {description && <p className="mt-0.5 hidden truncate text-sm text-[var(--ss-muted)] sm:block">{description}</p>}
            </div>
            <label className="relative hidden w-72 items-center md:flex">
              <span className="sr-only">Search admin tools</span>
              <Search size={16} className="pointer-events-none absolute left-3 text-[var(--ss-faint)]" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search or quick command…"
                className="input w-full !py-2 pl-9 pr-12 text-sm"
              />
              <kbd className="pointer-events-none absolute right-3 rounded border border-[var(--ss-line)] bg-[var(--ss-raised)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--ss-muted)]">⌘K</kbd>
            </label>
            <span className="hidden max-w-[220px] truncate rounded-full border border-[var(--ss-line)] bg-[var(--ss-surface)] px-3 py-1.5 text-xs text-[var(--ss-text)] md:inline-block" title={email ?? ''}>
              {email}
            </span>
            <AdminNotificationBell />
            <ThemeToggle />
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

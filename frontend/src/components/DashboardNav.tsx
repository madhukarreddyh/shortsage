'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { CalendarClock, LayoutDashboard, PlusCircle, Folder, Coins, Gift, CreditCard, LifeBuoy, MessageSquare, Settings, User, Palette, KeyRound, Users, LogOut, Receipt } from 'lucide-react';
import SignOutButton from '@/components/SignOutButton';
import { fetchApiAccess, fetchFlags, fetchWorkspaces, getActiveWorkspaceId, setActiveWorkspaceId, type WorkspaceSummary } from '@/lib/api';

/** Dashboard sidebar + mobile nav. Every item goes somewhere real:
 *  sections of the dashboard home are anchor links (#upload, #projects,
 *  #credits); the rest are real pages. Nothing here is a dead link.
 *  "Scheduled posts" only appears when the scheduler flag is on. */
const baseItems = [
  { href: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { href: '/dashboard/profile', label: 'Profile', icon: User },
  { href: '/dashboard#upload', label: 'Create Shorts', icon: PlusCircle },
  { href: '/dashboard#projects', label: 'My Projects', icon: Folder },
  { href: '/dashboard/brand-kit', label: 'Brand Kit', icon: Palette },
  { href: '/dashboard/workspaces', label: 'Workspaces', icon: Users },
  { href: '/dashboard#credits', label: 'Usage & Minutes', icon: Coins },
  { href: '/dashboard/topup', label: 'Buy minutes', icon: Coins },
  { href: '/dashboard/referrals', label: 'Refer & Earn', icon: Gift },
  { href: '/dashboard/upgrade', label: 'Billing', icon: CreditCard },
  { href: '/dashboard/invoices', label: 'My invoices', icon: Receipt },
  { href: '/faq', label: 'Help & Support', icon: LifeBuoy },
  { href: '/dashboard/support', label: 'Support', icon: MessageSquare },
  { href: '/dashboard/settings', label: 'Settings', icon: Settings },
];
const scheduleItem = { href: '/dashboard/schedule', label: 'Scheduled posts', icon: CalendarClock };
const apiItem = { href: '/dashboard/api', label: 'API access', icon: KeyRound };

function useHash(): string {
  const [hash, setHash] = useState('');
  useEffect(() => {
    const read = () => setHash(window.location.hash);
    read();
    window.addEventListener('hashchange', read);
    return () => window.removeEventListener('hashchange', read);
  }, []);
  return hash;
}

export default function DashboardNav() {
  const pathname = usePathname();
  const router = useRouter();
  const hash = useHash();
  const [schedulerOn, setSchedulerOn] = useState(false);
  const [apiAccess, setApiAccess] = useState(false);
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  // The workspace the upload form targets (localStorage, read after
  // mount so the server render and the first client render agree).
  const [storedActiveId, setStoredActiveId] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    fetchFlags().then((f) => { if (alive) setSchedulerOn(f.scheduler ?? false); }).catch(() => {});
    // API access shows ONLY for Business API buyers (and only while
    // the Public API is enabled) — everyone else sees nothing here.
    fetchApiAccess().then((a) => { if (alive) setApiAccess(a.has_access); }).catch(() => {});
    // Phase 7: the workspace switcher. A signed-out visitor gets a
    // 401 here — ignored, the nav simply shows no workspaces.
    fetchWorkspaces().then((w) => {
      if (!alive) return;
      setWorkspaces(w);
      // A stored workspace the user no longer belongs to is dropped
      // back to personal, so the switcher never shows a dead entry.
      const stored = getActiveWorkspaceId();
      if (stored && !w.some((x) => x.id === stored)) setActiveWorkspaceId(null);
      else setStoredActiveId(stored);
    }).catch(() => {});
    return () => { alive = false; };
  }, []);
  // Landing on a workspace page (switcher, bookmark, back button)
  // makes that workspace the active one for uploads.
  useEffect(() => {
    if (pathname.startsWith('/dashboard/workspaces/')) {
      const id = pathname.split('/')[3] ?? '';
      if (id) { setActiveWorkspaceId(id); setStoredActiveId(id); }
    }
  }, [pathname]);
  const withSchedule = schedulerOn ? [...baseItems.slice(0, 4), scheduleItem, ...baseItems.slice(4)] : baseItems;
  const items = apiAccess ? [...withSchedule, apiItem] : withSchedule;

  // The workspace the switcher is showing: the id in the URL when
  // on a workspace detail page, else the stored active workspace
  // (the one the upload form targets), else the personal workspace.
  const urlWorkspaceId = pathname.startsWith('/dashboard/workspaces/')
    ? pathname.split('/')[3] ?? ''
    : '';
  const currentWorkspaceId = urlWorkspaceId
    || (storedActiveId && workspaces.some((w) => w.id === storedActiveId) ? storedActiveId : '')
    || (workspaces.find((w) => w.kind === 'personal')?.id ?? '');
  // Switching is client-side navigation to that workspace's page —
  // the project list and usage change without a full reload. The
  // choice is also remembered, so the upload form on /dashboard
  // targets the same workspace afterwards.
  function switchWorkspace(id: string) {
    if (!id || id === currentWorkspaceId) return;
    setActiveWorkspaceId(id);
    setStoredActiveId(id);
    router.push(`/dashboard/workspaces/${id}`);
  }

  const isActive = (href: string): boolean => {
    const [path, anchor] = href.split('#');
    if (anchor) return pathname === path && hash === `#${anchor}`;
    if (href === '/dashboard') return pathname === '/dashboard' && !hash;
    return pathname === href || pathname.startsWith(`${href}/`);
  };

  return (
    <>
      {/* Mobile: horizontal chip nav (the sidebar is hidden below md). */}
      <nav className="mb-4 flex gap-2 overflow-x-auto pb-1 md:hidden" aria-label="Dashboard">
        {items.map((i) => {
          const active = isActive(i.href);
          return (
            <Link
              key={i.label}
              href={i.href}
              aria-current={active ? 'page' : undefined}
              className={`flex shrink-0 items-center gap-1.5 rounded-lg border px-3 py-1.5 text-sm font-medium ${
                active
                  ? 'border-[var(--ss-accent)] bg-brand-soft text-brand'
                  : 'border-[var(--ss-line-strong)] text-[var(--ss-muted)] hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)]'
              }`}
            >
              <i.icon size={16} />{i.label}
            </Link>
          );
        })}
      </nav>

      <aside className="hidden w-64 shrink-0 flex-col justify-between border-r border-[var(--ss-line)] bg-[var(--ss-sidebar)] p-4 md:flex" aria-label="Dashboard">
        <div>
          <nav className="space-y-1">
            {items.map((i) => (
              <Link key={i.label} href={i.href} aria-current={isActive(i.href) ? 'page' : undefined} className={`dash-nav-item ${isActive(i.href) ? 'dash-nav-item-active' : ''}`}>
                <i.icon size={18} />{i.label}
              </Link>
            ))}
            <SignOutButton className="dash-nav-item dash-nav-item-logout w-full" icon={<LogOut size={18} />} />
          </nav>
          {/* Phase 7: workspace switcher. Picking a workspace opens
              its page — projects and usage change without a reload. */}
          {workspaces.length > 0 && (
            <div className="surface mt-3 p-3">
              <p className="px-1 text-xs font-semibold uppercase tracking-wide text-[var(--ss-faint)]">Workspaces</p>
              <label className="sr-only" htmlFor="workspace-switcher">Switch workspace</label>
              <select
                id="workspace-switcher"
                className="input mt-2"
                value={currentWorkspaceId}
                onChange={(e) => switchWorkspace(e.target.value)}
              >
                {workspaces.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name}{w.kind === 'personal' ? ' (Personal)' : ''}
                  </option>
                ))}
              </select>
              <Link href="/dashboard/workspaces" className="mt-2 block px-1 text-sm text-[var(--ss-muted)] hover:text-[var(--ss-text)]">
                All workspaces
              </Link>
            </div>
          )}
        </div>
        <p className="mt-8 rounded-xl border border-[var(--ss-line)] bg-[var(--ss-surface)]/60 p-3 text-xs leading-relaxed text-[var(--ss-muted)]">
          Upload a video and ShortSage finds the best moments, cuts vertical Shorts and adds captions.
        </p>
      </aside>
    </>
  );
}

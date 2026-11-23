'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { CalendarClock, LayoutDashboard, PlusCircle, Folder, Coins, Gift, CreditCard, LifeBuoy, Settings, User } from 'lucide-react';
import SignOutButton from '@/components/SignOutButton';
import { fetchFlags } from '@/lib/api';

/** Dashboard sidebar + mobile nav. Every item goes somewhere real:
 *  sections of the dashboard home are anchor links (#upload, #projects,
 *  #credits); the rest are real pages. Nothing here is a dead link.
 *  "Scheduled posts" only appears when the scheduler flag is on. */
const baseItems = [
  { href: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { href: '/dashboard/profile', label: 'Profile', icon: User },
  { href: '/dashboard#upload', label: 'Create Shorts', icon: PlusCircle },
  { href: '/dashboard#projects', label: 'My Projects', icon: Folder },
  { href: '/dashboard#credits', label: 'Usage & Minutes', icon: Coins },
  { href: '/dashboard/topup', label: 'Buy minutes', icon: Coins },
  { href: '/dashboard/referrals', label: 'Refer & Earn', icon: Gift },
  { href: '/dashboard/upgrade', label: 'Billing', icon: CreditCard },
  { href: '/faq', label: 'Help & Support', icon: LifeBuoy },
  { href: '/dashboard/settings', label: 'Settings', icon: Settings },
];
const scheduleItem = { href: '/dashboard/schedule', label: 'Scheduled posts', icon: CalendarClock };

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
  const hash = useHash();
  const [schedulerOn, setSchedulerOn] = useState(false);
  useEffect(() => {
    let alive = true;
    fetchFlags().then((f) => { if (alive) setSchedulerOn(f.scheduler ?? false); }).catch(() => {});
    return () => { alive = false; };
  }, []);
  const items = schedulerOn ? [...baseItems.slice(0, 4), scheduleItem, ...baseItems.slice(4)] : baseItems;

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
                  ? 'border-[var(--ss-ember)] bg-brand-soft text-brand'
                  : 'border-[var(--ss-line-strong)] text-[var(--ss-muted)] hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)]'
              }`}
            >
              <i.icon size={16} />{i.label}
            </Link>
          );
        })}
      </nav>

      <aside className="hidden w-56 shrink-0 self-start md:sticky md:top-20 md:block" aria-label="Dashboard">
        <nav className="surface space-y-1 p-3">
          {items.map((i) => (
            <Link key={i.label} href={i.href} aria-current={isActive(i.href) ? 'page' : undefined} className={`nav-item ${isActive(i.href) ? 'nav-item-active' : ''}`}>
              <i.icon size={18} />{i.label}
            </Link>
          ))}
          <SignOutButton className="nav-item w-full" />
        </nav>
        <p className="mt-3 px-2 text-sm leading-relaxed text-[var(--ss-faint)]">
          Upload a video and ShortSage finds the best moments, cuts vertical Shorts and adds captions.
        </p>
      </aside>
    </>
  );
}

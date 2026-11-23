import Link from 'next/link';
import { Gift, LayoutDashboard, PlusCircle, Folder, Film, LayoutTemplate, Palette, Coins, CreditCard, LifeBuoy, Settings } from 'lucide-react';
import SignOutButton from '@/components/SignOutButton';
import RequireAuth from '@/components/RequireAuth';

export const metadata = { title: 'Dashboard | ShortSage', robots: { index: false, follow: false } };

const items = [
  { href: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { href: '/dashboard', label: 'Create Shorts', icon: PlusCircle },
  { href: '/dashboard', label: 'My Projects', icon: Folder },
  { href: '/dashboard', label: 'My Clips', icon: Film },
  { href: '/dashboard', label: 'Templates', icon: LayoutTemplate },
  { href: '/dashboard', label: 'Brand Settings', icon: Palette },
  { href: '/dashboard', label: 'Usage & Credits', icon: Coins },
  { href: '/dashboard/referrals', label: 'Refer & Earn', icon: Gift },
  { href: '/dashboard', label: 'Billing', icon: CreditCard },
  { href: '/dashboard', label: 'Help & Support', icon: LifeBuoy },
  { href: '/dashboard/settings', label: 'Settings', icon: Settings },
];

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="mx-auto flex max-w-6xl gap-6 px-4 py-8">
      <RequireAuth />
      <aside className="hidden w-56 shrink-0 md:block" aria-label="Dashboard">
        <nav className="card space-y-1 p-3">
          {items.map((i) => (
            <Link key={i.label} href={i.href} className="flex items-center gap-3 rounded-lg px-3 py-2 text-sm text-gray-300 hover:bg-[#23233a] hover:text-white"><i.icon size={18} />{i.label}</Link>
          ))}
          <SignOutButton className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm text-gray-300 hover:bg-[#23233a] hover:text-white" />
        </nav>
        <p className="mt-3 px-2 text-xs text-gray-500">Signed-in dashboard. Upload, projects and live job progress are live (Phase 2).</p>
      </aside>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

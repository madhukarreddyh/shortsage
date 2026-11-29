'use client';
import { useEffect, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import {
  LayoutDashboard, Users, Tag, Clock, CalendarDays, FileText,
  MessageSquare, Wallet, ShieldCheck, FileSignature, LogOut, Menu, X,
  MessagesSquare, UserCheck,
} from 'lucide-react';
import { staffMe, staffLogout, type StaffMember } from '@/lib/api';

/** Staff-area shell: sidebar nav for /staff. Links are shown only
 *  for features the member's server-side permissions allow — the
 *  server still rejects every call without the permission, the nav
 *  only hides the button. /handrika is never linked from here. */
export default function StaffShell({ children, active }: { children: ReactNode; active: string }) {
  const router = useRouter();
  const [member, setMember] = useState<StaffMember | null>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    staffMe()
      .then((d) => setMember(d.member))
      .catch(() => router.replace('/staff/login'));
  }, [router]);

  const perms = new Set(member?.permissions ?? []);
  const has = (p: string) => perms.has(p);
  const items: { key: string; href: string; label: string; icon: ReactNode }[] = [
    { key: 'dashboard', href: '/staff', label: 'Dashboard', icon: <LayoutDashboard size={18} /> },
    { key: 'agreement', href: '/staff/agreement', label: 'Agreement', icon: <FileSignature size={18} /> },
    { key: 'kyc', href: '/staff/kyc', label: 'Verification (KYC)', icon: <ShieldCheck size={18} /> },
    ...(has('users.view') ? [{ key: 'users', href: '/staff/users', label: 'Users', icon: <Users size={18} /> }] : []),
    ...(has('offers.view') ? [{ key: 'offers', href: '/staff/offers', label: 'Offers', icon: <Tag size={18} /> }] : []),
    ...(has('chat.view') || has('chat.reply') ? [{ key: 'chat', href: '/staff/chat', label: 'Live chat', icon: <MessagesSquare size={18} /> }] : []),
    { key: 'attendance', href: '/staff/attendance', label: 'Attendance', icon: <Clock size={18} /> },
    { key: 'leave', href: '/staff/leave', label: 'Leave', icon: <CalendarDays size={18} /> },
    { key: 'reports', href: '/staff/reports', label: 'My reports', icon: <FileText size={18} /> },
    { key: 'complaints', href: '/staff/complaints', label: 'Complaints', icon: <MessageSquare size={18} /> },
    { key: 'salary', href: '/staff/salary', label: 'Salary', icon: <Wallet size={18} /> },
    { key: 'team', href: '/staff/team', label: 'My team', icon: <UserCheck size={18} /> },
  ];

  async function logout() {
    await staffLogout();
    router.replace('/staff/login');
  }

  const nav = (
    <nav className="flex flex-col gap-1 p-3">
      {items.map((it) => (
        <Link
          key={it.key}
          href={it.href}
          onClick={() => setOpen(false)}
          className={`flex items-center gap-2 rounded-lg px-3 py-2 text-sm ${active === it.key ? 'bg-[#c9f24b] text-black text-black' : 'hover:bg-white/5'}`}
        >
          {it.icon}
          {it.label}
        </Link>
      ))}
      <button onClick={logout} className="mt-4 flex items-center gap-2 rounded-lg px-3 py-2 text-sm hover:bg-white/5">
        <LogOut size={18} /> Sign out
      </button>
    </nav>
  );

  return (
    <div className="min-h-screen bg-[var(--ss-canvas)] text-white">
      <header className="flex items-center justify-between border-b border-[#23252c] bg-[#111216] px-4 py-3">
        <div className="flex items-center gap-3">
          <button className="md:hidden" onClick={() => setOpen(!open)} aria-label="Menu">
            {open ? <X size={20} /> : <Menu size={20} />}
          </button>
          <span className="font-semibold">ShortSage Staff</span>
          <span className="chip chip-brand">Staff area</span>
        </div>
        <div className="text-sm text-white/70">
          {member ? `${member.name} — ${member.role_name}` : 'Loading...'}
        </div>
      </header>
      <div className="flex">
        <aside className="hidden w-56 shrink-0 border-r border-[#23252c] bg-[#111216] md:block">{nav}</aside>
        {open && <aside className="absolute z-20 w-56 border-r border-[#23252c] bg-[#111216] md:hidden">{nav}</aside>}
        <main className="min-w-0 flex-1 p-4 md:p-6">{children}</main>
      </div>
    </div>
  );
}

import DashboardNav from '@/components/DashboardNav';
import RequireAuth from '@/components/RequireAuth';

export const metadata = { title: 'Dashboard | ShortSage', robots: { index: false, follow: false } };

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6 px-4 py-6 md:flex-row">
      <RequireAuth />
      <DashboardNav />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

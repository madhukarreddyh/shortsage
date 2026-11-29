import DashboardNav from '@/components/DashboardNav';
import RequireAuth from '@/components/RequireAuth';

export const metadata = { title: 'Dashboard | ShortSage', robots: { index: false, follow: false } };

/** Dashboard shell (new studio design): full-width flex row, the
 *  sidebar on the left (hidden on small screens — the mobile chip
 *  nav in DashboardNav takes its place), the page content on the
 *  right with the design's generous padding. */
export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="mx-auto flex w-full max-w-[1720px] flex-1 flex-col gap-6 px-4 py-6 md:flex-row md:gap-0 md:p-0">
      <RequireAuth />
      <DashboardNav />
      <div className="min-w-0 flex-1 md:p-8 lg:p-10">{children}</div>
    </div>
  );
}

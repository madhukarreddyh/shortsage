import DashboardProjects from '@/components/DashboardProjects';

export const metadata = { title: 'Projects | ShortSage', robots: { index: false, follow: false } };

/** All of the signed-in user's projects. (The dashboard home shows
 *  the same list as "Recent projects"; this route was missing, so
 *  /dashboard/projects 404'd even though /dashboard/projects/[id]
 *  worked.) */
export default function ProjectsPage() {
  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div><h1 className="page-title md:text-4xl">Projects</h1><p className="mt-1 text-[var(--ss-muted)]">Every video you have uploaded. Open a project to see its clips, change its storage retention or delete it anytime.</p></div>
        <a href="/dashboard#upload" className="btn-brand">Upload a video</a>
      </div>
      <div className="surface mt-6 p-6">
        <DashboardProjects />
      </div>
    </div>
  );
}

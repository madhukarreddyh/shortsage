import Link from 'next/link';
import DashboardProjects from '@/components/DashboardProjects';
import DashboardCredits from '@/components/DashboardCredits';
import DashboardStorage from '@/components/DashboardStorage';
import UsageMeters from '@/components/UsageMeters';
import UploadForm from '@/components/UploadForm';

export default function Dashboard() {
  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div><h1 className="page-title md:text-4xl">Dashboard</h1><p className="mt-1 text-[var(--ss-muted)]">Your ShortSage studio overview.</p></div>
        <a href="#upload" className="btn-brand">Upload a video</a>
      </div>

      <div id="credits" className="mt-6 grid gap-4 sm:grid-cols-2">
        <DashboardCredits />
        <DashboardStorage />
      </div>

      <div className="mt-4">
        <UsageMeters />
      </div>

      <div id="upload" className="surface mt-6 scroll-mt-24 p-6">
        <h2 className="section-title">Upload a long video</h2>
        <p className="mt-2 text-[var(--ss-muted)]">Upload an mp4, mov or webm video. ShortSage stores it, checks it with ffprobe, and queues it for transcription and highlight finding.</p>
        <div className="mt-4">
          <UploadForm />
        </div>
      </div>

      <div id="projects" className="surface mt-6 scroll-mt-24 p-6">
        <h2 className="section-title">Recent projects</h2>
        <p className="mt-2 text-[var(--ss-muted)]">Open a project to see its clips, change its storage retention or delete it anytime.</p>
        <DashboardProjects />
      </div>

      <p className="mt-6 text-sm text-[var(--ss-faint)]">
        Need a different plan? <Link href="/dashboard/upgrade" className="font-semibold text-brand">See plans and upgrade →</Link>
      </p>
    </div>
  );
}

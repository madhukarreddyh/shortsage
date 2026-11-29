import Link from 'next/link';
import { Upload } from 'lucide-react';
import DashboardProjects from '@/components/DashboardProjects';
import DashboardCredits from '@/components/DashboardCredits';
import DashboardStorage from '@/components/DashboardStorage';
import DashboardUsage from '@/components/DashboardUsage';
import UploadForm from '@/components/UploadForm';
import { FlashSaleBanner } from '@/components/FlashSaleBanner';

/** Dashboard — the studio overview: plan & minutes, storage, the
 *  week's usage with Extra minutes, the upload form, recent
 *  projects. Everything shown comes from the server; the numbers
 *  on this page are never hardcoded. */
export default function Dashboard() {
  return (
    <div className="space-y-8">
      <FlashSaleBanner />
      <section className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between" data-purpose="dashboard-header">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-[var(--ss-text)] md:text-3xl">Dashboard</h1>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Your ShortSage studio overview.</p>
        </div>
        <a href="#upload" className="btn-brand">
          <Upload size={16} aria-hidden />
          Upload a video
        </a>
      </section>

      <section className="grid grid-cols-1 gap-6 md:grid-cols-2" data-purpose="metrics-summary">
        <DashboardCredits />
        <DashboardStorage />
      </section>

      <DashboardUsage />

      <section id="upload" className="surface scroll-mt-24 p-6 md:p-7" data-purpose="video-uploader">
        <h2 className="text-base font-semibold tracking-tight text-[var(--ss-text)]">Upload a long video</h2>
        <p className="mt-1 text-xs text-[var(--ss-muted)]">
          Upload an mp4, mov or webm video. ShortSage stores it, checks it with ffprobe, and queues it for transcription and highlight finding.
        </p>
        <div className="mt-6">
          <UploadForm />
        </div>
      </section>

      <section id="projects" className="surface scroll-mt-24 p-6 md:p-7" data-purpose="recent-projects">
        <h2 className="text-base font-semibold tracking-tight text-[var(--ss-text)]">Recent projects</h2>
        <p className="mt-1 text-xs text-[var(--ss-muted)]">Open a project to see its clips, change its storage retention or delete it anytime.</p>
        <DashboardProjects />
        <p className="pt-4 text-xs">
          <span className="text-[var(--ss-muted)]">Need a different plan? </span>
          <Link href="/dashboard/upgrade" className="font-medium text-brand hover:underline">See plans and upgrade →</Link>
        </p>
      </section>
    </div>
  );
}

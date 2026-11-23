import Link from 'next/link';
import DashboardProjects from '@/components/DashboardProjects';
import DashboardCredits from '@/components/DashboardCredits';
import DashboardStorage from '@/components/DashboardStorage';
import LiveProgressDemo from '@/components/LiveProgressDemo';
import UploadForm from '@/components/UploadForm';

const cards = [
  { label: 'Videos processed', value: '0' },
  { label: 'Clips created', value: '0' },
  { label: 'Minutes processed', value: '0' },
];

export default function Dashboard() {
  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div><h1 className="text-2xl font-bold md:text-3xl">Dashboard</h1><p className="mt-1 text-gray-400">Your ShortSage studio overview.</p></div>
      </div>
      <div className="mt-6 grid grid-cols-2 gap-4 lg:grid-cols-4">
        {cards.map((c) => (<div key={c.label} className="card p-5"><p className="text-sm text-gray-400">{c.label}</p><p className="mt-1 text-2xl font-bold">{c.value}</p></div>))}
        <DashboardCredits />
        <DashboardStorage />
      </div>
      <div className="card mt-6 p-6">
        <h2 className="text-lg font-semibold">Upload a long video</h2>
        <p className="mt-2 text-gray-400">Upload an mp4, mov or webm video. ShortSage stores it, checks it with ffprobe, and queues it for transcription and highlight finding.</p>
        <div className="mt-4">
          <UploadForm />
        </div>
      </div>
      <div className="card mt-6 p-6">
        <h2 className="text-lg font-semibold">Recent projects</h2>
        <DashboardProjects />
      </div>
      <div className="card mt-4 p-6">
        <h2 className="text-lg font-semibold">Live progress</h2>
        <LiveProgressDemo />
      </div>
      <div className="card mt-4 p-6">
        <h2 className="text-lg font-semibold">Recent clips</h2>
        <p className="mt-2 text-gray-400">No clips yet. Generated clips will appear here with preview, download and SRT options.</p>
      </div>
      <div className="card mt-4 p-6">
        <h2 className="text-lg font-semibold">My Projects</h2>
        <p className="mt-2 text-gray-400">Open a project to change its storage retention or delete it anytime. Demo project (before real uploads land in Phase 2):</p>
        <Link href="/dashboard/projects/demo" className="btn-ghost mt-4">Open demo project →</Link>
      </div>
      <p className="mt-4 text-xs text-gray-500">Note: usage numbers above are still placeholders — real usage loads from the API in a later phase. Projects, uploads and job progress on this page are real.</p>
    </div>
  );
}

'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchProjects, retentionLabel, type Project } from '@/lib/api';

/** Real project list (Phase 2) — loads GET /api/projects. */
export default function DashboardProjects() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    fetchProjects()
      .then(setProjects)
      .catch((e) => setError(e instanceof Error ? e.message : 'Could not load projects.'));
  }, []);

  if (error) return <p className="mt-2 text-sm text-red-300">{error}</p>;
  if (projects === null) return <p className="mt-2 text-[var(--ss-muted)]">Loading projects…</p>;
  if (projects.length === 0) {
    return (
      <div className="mt-2">
        <p className="text-[var(--ss-muted)]">No projects yet. Upload your first long video and ShortSage will transcribe it, find the best moments and render vertical Shorts.</p>
        <a href="#upload" className="btn-brand mt-3 inline-flex">Upload your first video</a>
      </div>
    );
  }
  return (
    <ul className="mt-3 space-y-2">
      {projects.map((p) => (
        <li key={p.id}>
          <Link href={`/dashboard/projects/${p.id}`} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--ss-line)] px-3 py-2 text-sm hover:bg-[var(--ss-raised)]">
            <span className="font-medium">{p.name}</span>
            <span className="text-[var(--ss-muted)]">
              {p.status}
              {p.duration_sec != null ? ` · ${Math.round(p.duration_sec)}s` : ''}
              {p.plan_slug ? ` · ${p.plan_slug}` : ''}
              {p.retention_days !== undefined ? ` · ${retentionLabel(p.retention_days)}` : ''}
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

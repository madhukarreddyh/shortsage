'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { Video } from 'lucide-react';
import { fetchProjects, expiryCountdown, retentionLabel, type Project } from '@/lib/api';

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
    <ul className="mt-4 space-y-2">
      {projects.map((p) => {
        const cd = expiryCountdown(p.expires_at);
        return (
        <li key={p.id}>
          <Link href={`/dashboard/projects/${p.id}`} className="group flex flex-col justify-between gap-3 rounded-xl border border-[var(--ss-line)] bg-[var(--ss-sidebar)] p-4 transition-colors hover:border-[var(--ss-line-strong)] sm:flex-row sm:items-center">
            <span className="flex items-center gap-3">
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[var(--ss-raised)] text-[var(--ss-muted)]">
                <Video size={16} aria-hidden />
              </span>
              <span className="text-xs font-semibold tracking-tight text-[var(--ss-text)] transition-colors group-hover:text-[var(--ss-accent-text)]">{p.name}</span>
            </span>
            <span className="font-mono text-xs text-[var(--ss-muted)]">
              {p.status}
              {p.duration_sec != null ? ` · ${Math.round(p.duration_sec)}s` : ''}
              {p.plan_slug ? ` · ${p.plan_slug}` : ''}
              {p.retention_days !== undefined ? ` · ${retentionLabel(p.retention_days)}` : ''}
              {!cd.permanent && !cd.expired ? (
                <span className={cd.urgency === 'urgent' ? 'font-medium text-red-300' : cd.urgency === 'soon' ? 'font-medium text-amber-300' : ''}> · {cd.label}</span>
              ) : null}
            </span>
          </Link>
        </li>
        );
      })}
    </ul>
  );
}

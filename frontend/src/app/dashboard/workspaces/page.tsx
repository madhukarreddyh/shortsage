'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import {
  ApiError, createWorkspace, fetchWorkspaces, seatsLine,
  type WorkspaceSummary,
} from '@/lib/api';
import { isSignedIn } from '@/lib/auth';

/** Workspaces — every room the signed-in user is a member of.
 *  Personal first, then by updated_at desc (server-sorted). The
 *  seats line is exact spec copy: "3 of 5 seats used" / "Unlimited
 *  seats". */
export default function WorkspacesPage() {
  const router = useRouter();
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(true);
  const [name, setName] = useState('');
  const [creating, setCreating] = useState(false);

  function toLogin() {
    router.push('/login?next=/dashboard/workspaces');
  }

  async function load() {
    setLoading(true); setError('');
    try {
      setWorkspaces(await fetchWorkspaces());
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { toLogin(); return; }
      setError(err instanceof Error ? err.message : 'Could not load workspaces.');
    }
    setLoading(false);
  }

  useEffect(() => {
    if (!isSignedIn()) { toLogin(); return; }
    load();
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, []);

  async function create() {
    const clean = name.trim();
    if (!clean) { setError('Enter a workspace name.'); return; }
    setCreating(true); setError(''); setMessage('');
    try {
      const ws = await createWorkspace(clean);
      setName('');
      setMessage(`Workspace "${ws.name}" created.`);
      await load();
      router.push(`/dashboard/workspaces/${ws.id}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { toLogin(); return; }
      setError(err instanceof Error ? err.message : 'Could not create the workspace.');
    }
    setCreating(false);
  }

  return (
    <div>
      <h1 className="text-2xl font-bold">Workspaces</h1>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        A workspace is a shared room for a team. Projects and processing minutes are shared inside it.
      </p>

      {error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">New workspace</h2>
        <div className="mt-3 flex flex-wrap gap-2">
          <input
            id="new-workspace-name"
            className="input min-w-52 flex-1"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Workspace name"
            maxLength={100}
            onKeyDown={(e) => { if (e.key === 'Enter') create(); }}
          />
          <button type="button" className="btn-primary" onClick={create} disabled={creating}>
            {creating ? 'Creating…' : 'New workspace'}
          </button>
        </div>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Your workspaces</h2>
        {loading && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {!loading && workspaces.length === 0 && (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">You are not in any workspace yet. Create one above to start a team room.</p>
        )}
        {workspaces.length > 0 && (
          <ul className="mt-4 space-y-3">
            {workspaces.map((w) => (
              <li key={w.id} className="rounded-lg border border-[var(--ss-line)] p-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <Link href={`/dashboard/workspaces/${w.id}`} className="text-base font-semibold hover:underline">
                    {w.name}
                  </Link>
                  <span className="text-xs text-[var(--ss-faint)]">
                    {w.kind === 'personal' ? 'Personal' : 'Team'} · {w.my_role}
                  </span>
                </div>
                <p className="mt-1 text-sm text-[var(--ss-muted)]">
                  {seatsLine(w.seats_used, w.seat_limit)}
                  {' · '}{w.member_count} {w.member_count === 1 ? 'member' : 'members'}
                  {' · '}Owner: {w.owner_email}
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

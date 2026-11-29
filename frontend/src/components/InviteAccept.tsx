'use client';
import { Suspense, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { ApiError, acceptWorkspaceInvite } from '@/lib/api';
import { isSignedIn } from '@/lib/auth';

/** Accept a workspace invite. There is NO public invite-preview
 *  endpoint (it would let anyone probe tokens), so before sign-in
 *  this page says only: "Sign in to accept your invite." Once
 *  signed in it calls POST /api/workspaces/invites/accept once with
 *  the token from the URL. A brand-new user registers first, then
 *  returns to this same link — the token stays in the URL. */
function AcceptInviteInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const token = searchParams.get('token') ?? '';
  const [state, setState] = useState<'need-signin' | 'accepting' | 'done' | 'error'>(
    isSignedIn() ? 'accepting' : 'need-signin',
  );
  const [error, setError] = useState('');
  const [workspaceName, setWorkspaceName] = useState('');
  const [role, setRole] = useState('');
  // Accept exactly once — StrictMode double-effect must not fire
  // the accept twice (a second accept would 409 INVITE_ALREADY_USED).
  const acceptedRef = useRef(false);

  useEffect(() => {
    if (!token) { setState('error'); setError('This invite link is missing its token. Ask the person who invited you to send it again.'); return; }
    if (!isSignedIn()) { setState('need-signin'); return; }
    if (acceptedRef.current) return;
    acceptedRef.current = true;
    setState('accepting');
    acceptWorkspaceInvite(token)
      .then((res) => {
        setWorkspaceName(res.workspace.name);
        setRole(res.role);
        setState('done');
      })
      .catch((err: unknown) => {
        if (err instanceof ApiError && err.status === 401) {
          router.push(`/login?next=${encodeURIComponent(`/invite/accept?token=${token}`)}`);
          return;
        }
        setError(err instanceof Error ? err.message : 'Could not accept the invite.');
        setState('error');
      });
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [token]);

  return (
    <div className="mx-auto max-w-xl px-4 py-12">
      <h1 className="text-2xl font-bold">Join a workspace</h1>

      {state === 'need-signin' && (
        <div className="card mt-6 p-5">
          <p className="text-sm text-[var(--ss-muted)]">Sign in to accept your invite.</p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            If you do not have a ShortSage account yet, create one first with the same email address the invite was sent to, then use the link again.
          </p>
          <div className="mt-4 flex flex-wrap gap-2">
            <Link href={`/login?next=${encodeURIComponent(`/invite/accept?token=${token}`)}`} className="btn-primary">Sign in</Link>
            <Link href={`/register?next=${encodeURIComponent(`/invite/accept?token=${token}`)}`} className="btn-ghost">Create an account</Link>
          </div>
        </div>
      )}

      {state === 'accepting' && (
        <p className="mt-6 text-sm text-[var(--ss-muted)]">Accepting your invite…</p>
      )}

      {state === 'done' && (
        <div className="card mt-6 p-5">
          <p role="status" className="text-sm">
            You joined <span className="font-semibold">{workspaceName}</span> as {role}.
          </p>
          <Link href="/dashboard/workspaces" className="btn-primary mt-4 inline-block">Go to workspaces</Link>
        </div>
      )}

      {state === 'error' && (
        <div className="card mt-6 p-5">
          <p role="alert" className="text-sm text-red-300">{error}</p>
          <Link href="/dashboard/workspaces" className="btn-primary mt-4 inline-block">Go to workspaces</Link>
        </div>
      )}
    </div>
  );
}

export default function InviteAccept() {
  return (
    <Suspense fallback={<p className="mx-auto max-w-xl px-4 py-12 text-sm text-[var(--ss-muted)]">Loading…</p>}>
      <AcceptInviteInner />
    </Suspense>
  );
}

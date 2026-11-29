'use client';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import {
  ApiError, createShareLink, createWorkspaceInvite, deleteWorkspace, disconnectWorkspaceConnection,
  fetchWorkspaceProjects, fetchWorkspaceSummary, leaveWorkspace, listShareLinks, listWorkspaceConnections,
  listWorkspaceInvites, removeWorkspaceMember, renameWorkspace, resendWorkspaceInvite, revokeShareLink,
  revokeWorkspaceInvite, seatsLine, setActiveWorkspaceId, setWorkspaceMemberCap, setWorkspaceMemberPosting, setWorkspaceMemberRole,
  transferWorkspace, workspaceConnectionAuthUrl, workspaceMetaExchange, workspaceMetaSelectPage,
  workspaceTiktokExchange, workspaceYoutubeExchange,
  type MetaPage, type Project, type ShareLink, type WorkspaceConnection, type WorkspaceDetail,
  type WorkspaceInvite, type WorkspaceMember, type WorkspaceRole,
} from '@/lib/api';
import { isSignedIn } from '@/lib/auth';

function fmtMinutes(n: number | null): string {
  if (n === null || n === undefined) return 'Unlimited';
  return `${Math.round(n * 10) / 10} min`;
}

function fmtBytes(n: number): string {
  if (n >= 1024 ** 3) return `${Math.round((n / 1024 ** 3) * 10) / 10} GB`;
  if (n >= 1024 ** 2) return `${Math.round((n / 1024 ** 2) * 10) / 10} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

const ROLE_LABELS: Record<string, string> = {
  admin: 'Admin — can manage members and billing',
  editor: 'Editor — can edit and publish',
  viewer: 'Viewer — can only view',
};

/** Workspace detail. Page load makes exactly TWO API calls —
 *  GET /api/workspaces/{id}/summary + GET /api/projects?workspace_id={id}
 *  (§3.8). The StrictMode double-effect is guarded with a ref, the
 *  way the upload-job poll was guarded: fetch once, cache in state.
 *  Invites and share links load only on demand (a click), never on
 *  page load. Buttons are hidden by role; the server is the real
 *  gate on every call. */
export default function WorkspaceDetailPage() {
  const params = useParams();
  const router = useRouter();
  const id = String(params.id ?? '');
  const [detail, setDetail] = useState<WorkspaceDetail | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  // Page-load guard: React StrictMode runs the effect twice in dev —
  // the ref makes the two-call load happen exactly once.
  const loadedRef = useRef(false);

  // Rename / transfer / delete (Owner/Admin, Owner only).
  const [renameName, setRenameName] = useState('');
  const [transferEmail, setTransferEmail] = useState('');
  const [confirmDelete, setConfirmDelete] = useState(false);

  // Invite form (Owner/Admin only).
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteRole, setInviteRole] = useState<'admin' | 'editor' | 'viewer'>('editor');
  const [inviteCanPost, setInviteCanPost] = useState(false);
  const [invites, setInvites] = useState<WorkspaceInvite[] | null>(null);
  const [invitesOpen, setInvitesOpen] = useState(false);
  const [inviteNote, setInviteNote] = useState('');

  // Per-member cap inputs, keyed by email (blank = no cap).
  const [capDrafts, setCapDrafts] = useState<Record<string, string>>({});

  // Share links, loaded on demand per project.
  const [shareLinks, setShareLinks] = useState<Record<string, ShareLink[]>>({});
  const [shareOpen, setShareOpen] = useState<Record<string, boolean>>({});
  const [shareExpiry, setShareExpiry] = useState<Record<string, string>>({});
  const [newShareUrl, setNewShareUrl] = useState<Record<string, { url: string; expiresAt: string }>>({});

  // Connected accounts (§5.6 / §11.5, team workspaces only): the
  // workspace's own YouTube / Instagram / Facebook / TikTok
  // accounts. Any member may read the list; only Owner/Admin may
  // connect or disconnect. Loaded on demand (a click), never on
  // page load — the page load stays at 2 calls (§3.8). YouTube and
  // TikTok use the code-paste flow; Meta redirects back here with
  // ?code=...&state=... and the pending flow is read back from
  // sessionStorage (same pattern as Settings).
  const [wsConns, setWsConns] = useState<WorkspaceConnection[] | null>(null);
  const [wsConnsOpen, setWsConnsOpen] = useState(false);
  const [wsConnError, setWsConnError] = useState('');
  const [wsConnMessage, setWsConnMessage] = useState('');
  const [wsConnBusy, setWsConnBusy] = useState(false);
  const [wsYtAuthUrl, setWsYtAuthUrl] = useState('');
  const [wsYtCode, setWsYtCode] = useState('');
  const [wsTtAuthUrl, setWsTtAuthUrl] = useState('');
  const [wsTtCode, setWsTtCode] = useState('');
  const [wsMetaPages, setWsMetaPages] = useState<MetaPage[]>([]);
  const [wsMetaProvider, setWsMetaProvider] = useState<'instagram' | 'facebook'>('instagram');
  const [wsMetaPageId, setWsMetaPageId] = useState('');

  function toLogin() {
    router.push(`/login?next=/dashboard/workspaces/${id}`);
  }

  function fail(err: unknown, fallback: string) {
    if (err instanceof ApiError && err.status === 401) { toLogin(); return; }
    setError(err instanceof Error ? err.message : fallback);
  }

  async function load() {
    setLoading(true); setError('');
    try {
      const [d, p] = await Promise.all([fetchWorkspaceSummary(id), fetchWorkspaceProjects(id)]);
      setDetail(d);
      setProjects(p);
      setRenameName(d.workspace.name);
      setCapDrafts(Object.fromEntries(d.members.map((m) => [m.email, m.cap_minutes === null ? '' : String(m.cap_minutes)])));
    } catch (err) {
      fail(err, 'Could not load this workspace.');
    }
    setLoading(false);
  }

  useEffect(() => {
    if (!isSignedIn()) { toLogin(); return; }
    if (!id) return;
    // Fetch once, cache in state — the StrictMode double-effect
    // must not fire the page load twice (§3.8: at most 2 calls).
    if (loadedRef.current) return;
    loadedRef.current = true;
    load();
    // Meta OAuth callback: Meta redirects back here with
    // ?code=...&state=... after the Owner/Admin signs in with
    // Facebook to connect the workspace account.
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    const state = params.get('state');
    if (code && state) {
      // Clean the code out of the address bar, then finish the flow.
      router.replace(`/dashboard/workspaces/${id}`);
      finishWsMetaConnect(code, state);
    }
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [id]);

  const ws = detail?.workspace ?? null;
  const myRole: WorkspaceRole | null = ws?.my_role ?? null;
  const isOwner = myRole === 'owner';
  const isAdmin = isOwner || myRole === 'admin';
  // The caller's own member row, matched by the signed-in email in
  // the session — used for the "your weekly allowance" line.
  const myEmail = (() => {
    try {
      const raw = window.localStorage.getItem('shortsage-auth');
      const parsed = raw ? JSON.parse(raw) as { user?: { email?: string } } : null;
      return (parsed?.user?.email ?? '').toLowerCase();
    } catch { return ''; }
  })();
  const me = detail?.members.find((m) => m.email.toLowerCase() === myEmail) ?? null;

  async function refresh() {
    try {
      const d = await fetchWorkspaceSummary(id);
      setDetail(d);
      setRenameName(d.workspace.name);
      setCapDrafts(Object.fromEntries(d.members.map((m) => [m.email, m.cap_minutes === null ? '' : String(m.cap_minutes)])));
    } catch (err) { fail(err, 'Could not refresh this workspace.'); }
  }

  async function doRename() {
    if (!ws || !renameName.trim() || renameName.trim() === ws.name) return;
    setBusy(true); setError(''); setMessage('');
    try {
      await renameWorkspace(id, renameName.trim());
      setMessage('Workspace renamed.');
      await refresh();
    } catch (err) { fail(err, 'Could not rename the workspace.'); }
    setBusy(false);
  }

  async function doLeave() {
    setBusy(true); setError(''); setMessage('');
    try {
      await leaveWorkspace(id);
      router.push('/dashboard/workspaces');
    } catch (err) { fail(err, 'Could not leave the workspace.'); }
    setBusy(false);
  }

  async function doDelete() {
    setBusy(true); setError(''); setMessage('');
    try {
      await deleteWorkspace(id);
      router.push('/dashboard/workspaces');
    } catch (err) { fail(err, 'Could not delete the workspace.'); }
    setBusy(false);
  }

  async function doTransfer() {
    const email = transferEmail.trim().toLowerCase();
    if (!email) { setError('Enter the new owner’s email address.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      await transferWorkspace(id, email);
      setMessage(`Ownership moved to ${email}. You are now an admin.`);
      setTransferEmail('');
      await refresh();
    } catch (err) { fail(err, 'Could not transfer ownership.'); }
    setBusy(false);
  }

  async function doInvite() {
    const email = inviteEmail.trim().toLowerCase();
    if (!email) { setError('Enter an email address to invite.'); return; }
    setBusy(true); setError(''); setMessage(''); setInviteNote('');
    try {
      const res = await createWorkspaceInvite(id, { email, role: inviteRole, can_post_social: inviteCanPost });
      setInviteEmail(''); setInviteCanPost(false);
      setMessage(`Invite sent to ${email} as ${inviteRole}.`);
      if (res.invite.seats_remaining === 0) {
        setInviteNote('This workspace is full. Ask the owner to remove a member or upgrade the plan.');
      } else if (!res.email_sent) {
        setInviteNote('The invite email could not be sent — share the accept link with them directly.');
      }
      if (invitesOpen) setInvites(await listWorkspaceInvites(id, 'pending'));
      await refresh();
    } catch (err) { fail(err, 'Could not send the invite.'); }
    setBusy(false);
  }

  async function toggleInvites() {
    const next = !invitesOpen;
    setInvitesOpen(next);
    if (next && invites === null) {
      try { setInvites(await listWorkspaceInvites(id, 'pending')); }
      catch (err) { fail(err, 'Could not load pending invites.'); }
    }
  }

  async function doResendInvite(inviteId: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      await resendWorkspaceInvite(id, inviteId);
      setMessage('Invite sent again.');
    } catch (err) { fail(err, 'Could not resend the invite.'); }
    setBusy(false);
  }

  async function doRevokeInvite(inviteId: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      await revokeWorkspaceInvite(id, inviteId);
      setMessage('Invite revoked.');
      setInvites(await listWorkspaceInvites(id, 'pending'));
      await refresh();
    } catch (err) { fail(err, 'Could not revoke the invite.'); }
    setBusy(false);
  }

  async function doSetRole(m: WorkspaceMember, role: 'admin' | 'editor' | 'viewer') {
    setBusy(true); setError(''); setMessage('');
    try {
      await setWorkspaceMemberRole(id, m.email, role);
      setMessage(`${m.email} is now ${role}.`);
      await refresh();
    } catch (err) { fail(err, 'Could not change the role.'); }
    setBusy(false);
  }

  async function doSetCap(m: WorkspaceMember) {
    const raw = (capDrafts[m.email] ?? '').trim();
    const cap = raw === '' ? null : Math.max(0, Number(raw));
    if (raw !== '' && !Number.isFinite(cap)) { setError('Enter a number of minutes, or leave it blank for no cap.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      await setWorkspaceMemberCap(id, m.email, cap);
      setMessage(cap === null ? `Weekly cap removed for ${m.email}.` : `Weekly cap set to ${cap} minutes for ${m.email}.`);
      await refresh();
    } catch (err) { fail(err, 'Could not set the weekly cap.'); }
    setBusy(false);
  }

  async function doSetPosting(m: WorkspaceMember, value: boolean) {
    setBusy(true); setError(''); setMessage('');
    try {
      await setWorkspaceMemberPosting(id, m.email, value);
      setMessage(value ? `${m.email} can now post to social accounts.` : `${m.email} can no longer post to social accounts.`);
      await refresh();
    } catch (err) { fail(err, 'Could not change the posting permission.'); }
    setBusy(false);
  }

  async function doRemoveMember(m: WorkspaceMember) {
    setBusy(true); setError(''); setMessage('');
    try {
      await removeWorkspaceMember(id, m.email);
      setMessage(`${m.email} removed from the workspace.`);
      await refresh();
    } catch (err) { fail(err, 'Could not remove the member.'); }
    setBusy(false);
  }

  async function toggleShareLinks(projectId: string) {
    const next = !shareOpen[projectId];
    setShareOpen((prev) => ({ ...prev, [projectId]: next }));
    if (next && !shareLinks[projectId]) {
      try {
        const links = await listShareLinks(id, projectId);
        setShareLinks((prev) => ({ ...prev, [projectId]: links }));
      } catch (err) { fail(err, 'Could not load share links.'); }
    }
  }

  async function doCreateShareLink(projectId: string) {
    const days = Math.min(30, Math.max(1, Number(shareExpiry[projectId] ?? 7) || 7));
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await createShareLink(id, projectId, days);
      setNewShareUrl((prev) => ({ ...prev, [projectId]: { url: res.url, expiresAt: res.share_link.expires_at } }));
      setShareLinks((prev) => ({ ...prev, [projectId]: [res.share_link, ...(prev[projectId] ?? [])] }));
      setShareOpen((prev) => ({ ...prev, [projectId]: true }));
    } catch (err) { fail(err, 'Could not create the share link.'); }
    setBusy(false);
  }

  async function doRevokeShareLink(projectId: string, linkId: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      await revokeShareLink(id, linkId);
      setMessage('Share link revoked.');
      const links = await listShareLinks(id, projectId);
      setShareLinks((prev) => ({ ...prev, [projectId]: links }));
    } catch (err) { fail(err, 'Could not revoke the share link.'); }
    setBusy(false);
  }

  // --- Connected accounts (§5.6 / §11.5, team only) ---
  async function loadWsConnections() {
    try {
      setWsConns(await listWorkspaceConnections(id));
    } catch (err) { fail(err, 'Could not load connected accounts.'); }
  }

  async function toggleWsConnections() {
    const next = !wsConnsOpen;
    setWsConnsOpen(next);
    if (next && !wsConns) await loadWsConnections();
  }

  async function startWsYoutubeConnect() {
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      const r = await workspaceConnectionAuthUrl(id, 'youtube');
      setWsYtAuthUrl(r.auth_url);
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : 'Could not start the YouTube sign-in.');
    }
    setWsConnBusy(false);
  }

  async function finishWsYoutubeConnect() {
    if (!wsYtCode.trim()) { setWsConnError('Paste the code from the Google sign-in page first.'); return; }
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      const r = await workspaceYoutubeExchange(id, wsYtCode.trim());
      setWsConnMessage(r.channel_title ? `YouTube connected for this workspace: ${r.channel_title}.` : 'YouTube connected for this workspace.');
      setWsYtAuthUrl(''); setWsYtCode('');
      await loadWsConnections();
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : 'Could not connect YouTube.');
    }
    setWsConnBusy(false);
  }

  async function startWsTiktokConnect() {
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      const r = await workspaceConnectionAuthUrl(id, 'tiktok');
      setWsTtAuthUrl(r.auth_url);
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : 'Could not start the TikTok sign-in.');
    }
    setWsConnBusy(false);
  }

  async function finishWsTiktokConnect() {
    if (!wsTtCode.trim()) { setWsConnError('Paste the code from the TikTok sign-in page first.'); return; }
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      const r = await workspaceTiktokExchange(id, wsTtCode.trim());
      setWsConnMessage(r.account_name ? `TikTok connected for this workspace: ${r.account_name}.` : 'TikTok connected for this workspace.');
      setWsTtAuthUrl(''); setWsTtCode('');
      await loadWsConnections();
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : 'Could not connect TikTok.');
    }
    setWsConnBusy(false);
  }

  // Meta connect (Instagram or Facebook, both via Facebook Login).
  // Meta redirects back to this page with ?code=...&state=...; the
  // pending flow (provider, redirect URI, one-time state, workspace)
  // is read back from sessionStorage, and the state must belong to
  // this workspace — the server enforces the same binding.
  async function startWsMetaConnect(provider: 'instagram' | 'facebook') {
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      const r = await workspaceConnectionAuthUrl(id, provider);
      sessionStorage.setItem('shortsage-meta-oauth-workspace', JSON.stringify({
        provider: r.provider, redirect_uri: r.redirect_uri, state: r.state, workspace_id: id,
      }));
      window.location.href = r.auth_url;
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : 'Could not start the Meta sign-in.');
      setWsConnBusy(false);
    }
  }

  async function finishWsMetaConnect(code: string, returnedState: string) {
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      const raw = sessionStorage.getItem('shortsage-meta-oauth-workspace');
      sessionStorage.removeItem('shortsage-meta-oauth-workspace');
      if (!raw) { setWsConnError('That Meta sign-in was started in another tab or has expired — start the connect flow again.'); setWsConnBusy(false); return; }
      const pending = JSON.parse(raw) as { provider: string; redirect_uri: string; state: string; workspace_id: string };
      if (pending.workspace_id !== id || pending.state !== returnedState) {
        setWsConnError('That Meta sign-in does not match the one you started — start the connect flow again.');
        setWsConnBusy(false);
        return;
      }
      const provider = (pending.provider === 'facebook' ? 'facebook' : 'instagram') as 'instagram' | 'facebook';
      const r = await workspaceMetaExchange(id, code, provider, pending.redirect_uri ?? '', returnedState);
      setWsMetaProvider(provider);
      setWsMetaPages(r.pages);
      setWsMetaPageId(r.pages.length === 1 ? r.pages[0].id : '');
      setWsConnMessage(r.message);
      setWsConnsOpen(true);
      await loadWsConnections();
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : 'Could not connect with Meta.');
    }
    setWsConnBusy(false);
  }

  async function finishWsMetaSelectPage() {
    if (!wsMetaPageId) { setWsConnError('Pick a Page first.'); return; }
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      const r = await workspaceMetaSelectPage(id, wsMetaPageId);
      setWsConnMessage(wsMetaProvider === 'instagram'
        ? `Instagram connected for this workspace: ${r.account_name || r.page_name || 'your professional account'}.`
        : `Facebook connected for this workspace: Page ${r.page_name || ''}.`);
      setWsMetaPages([]); setWsMetaPageId('');
      await loadWsConnections();
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : 'Could not connect that Page.');
    }
    setWsConnBusy(false);
  }

  async function disconnectWsConnection(provider: string, label: string) {
    setWsConnBusy(true); setWsConnError(''); setWsConnMessage('');
    try {
      await disconnectWorkspaceConnection(id, provider);
      setWsConnMessage(`${label} disconnected from this workspace — its stored sign-in is deleted.`);
      await loadWsConnections();
    } catch (e) {
      setWsConnError(e instanceof Error ? e.message : `Could not disconnect ${label}.`);
    }
    setWsConnBusy(false);
  }

  // An Admin cannot manage the Owner or another Admin — only the
  // Owner manages Admins. These controls hide for those rows when
  // the viewer is an Admin (not the Owner).
  function canManage(m: WorkspaceMember): boolean {
    if (!isAdmin) return false;
    if (m.email.toLowerCase() === myEmail) return false; // never manage yourself here
    if (m.role === 'owner') return false;
    if (!isOwner && m.role === 'admin') return false;
    return true;
  }

  if (loading) {
    return (
      <div>
        <h1 className="text-2xl font-bold">Workspace</h1>
        <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
      </div>
    );
  }

  if (!detail || !ws) {
    return (
      <div>
        <h1 className="text-2xl font-bold">Workspace</h1>
        {error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        <p className="mt-4 text-sm text-[var(--ss-muted)]">This workspace was not found, or you are not a member of it.</p>
        <Link href="/dashboard/workspaces" className="mt-4 inline-block text-sm font-semibold hover:underline">Back to workspaces</Link>
      </div>
    );
  }

  const usage = detail.usage;
  const myCap = ws.my_cap_minutes;
  const myCapUsed = me?.cap_used ?? 0;

  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-2xl font-bold">{ws.name}</h1>
        <span className="text-sm text-[var(--ss-faint)]">
          {ws.kind === 'personal' ? 'Personal' : 'Team'} · {ws.my_role} · {ws.status}
        </span>
      </div>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        {seatsLine(ws.seats_used, ws.seat_limit)}
        {' · '}Owner: {ws.owner_email}
      </p>

      {error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {inviteNote && <p role="status" className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">{inviteNote}</p>}

      {/* Usage — Owner/Admin only; Editors and Viewers get usage: null. */}
      {usage && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Minutes this week</h2>
          <p className="mt-2 text-sm">
            <span className="font-semibold tabular-nums">{fmtMinutes(usage.weekly.used)}</span>
            {' of '}
            <span className="font-semibold tabular-nums">{fmtMinutes(usage.weekly.limit)}</span>
            {' used'}
            {usage.weekly.resets_at && (
              <span className="text-[var(--ss-muted)]"> · renews {new Date(usage.weekly.resets_at).toLocaleDateString()}</span>
            )}
          </p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            Extra minutes: <span className="font-semibold text-[var(--ss-text)] tabular-nums">{fmtMinutes(usage.extra_minutes)}</span>
            {' · '}Storage: <span className="font-semibold text-[var(--ss-text)]">{fmtBytes(usage.storage.used_bytes)} of {fmtBytes(usage.storage.limit_bytes)}</span>
          </p>
          {myCap !== null && (
            <p className="mt-2 text-sm text-[var(--ss-muted)]">
              Your weekly allowance: <span className="font-semibold text-[var(--ss-text)]">{fmtMinutes(myCapUsed)} of {fmtMinutes(myCap)} used</span>
            </p>
          )}
          {usage.members.length > 0 && (
            <ul className="mt-4 space-y-2 text-sm">
              {usage.members.map((m) => (
                <li key={m.email} className="flex flex-wrap items-baseline justify-between gap-2 rounded-lg border border-[var(--ss-line)] p-3">
                  <span><span className="font-semibold">{m.email}</span>{' · '}<span className="text-[var(--ss-muted)]">{m.role}</span></span>
                  <span className="tabular-nums">
                    {fmtMinutes(m.used)} used
                    {m.cap_minutes !== null && ` · cap ${fmtMinutes(m.cap_minutes)} (${fmtMinutes(m.cap_remaining)} left)`}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {!usage && myCap !== null && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Your weekly allowance</h2>
          <p className="mt-2 text-sm">{fmtMinutes(myCapUsed)} of {fmtMinutes(myCap)} used this week.</p>
        </section>
      )}

      {/* Members */}
      <section className="card mt-6 p-5">
        <h2 className="section-title">Members ({detail.members.length})</h2>
        <ul className="mt-4 space-y-4">
          {detail.members.map((m) => (
            <li key={m.email} className="rounded-lg border border-[var(--ss-line)] p-4">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <span className="font-semibold">{m.email}</span>
                <span className="text-sm text-[var(--ss-muted)]">
                  {m.role}
                  {m.cap_minutes !== null && ` · cap ${fmtMinutes(m.cap_minutes)} (${fmtMinutes(m.cap_remaining)} left)`}
                  {m.cap_minutes === null && m.cap_used > 0 && ` · ${fmtMinutes(m.cap_used)} used`}
                </span>
              </div>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">
                Can post to social accounts: {m.can_post_social ? 'Yes' : 'No'}
                {' · '}Joined {m.joined_at ? new Date(m.joined_at).toLocaleDateString() : '—'}
              </p>
              {isAdmin && canManage(m) && (
                <div className="mt-3 flex flex-wrap items-end gap-3">
                  <div>
                    <label className="label" htmlFor={`role-${m.email}`}>Role</label>
                    <select id={`role-${m.email}`} className="input" value={m.role} disabled={busy} onChange={(e) => doSetRole(m, e.target.value as 'admin' | 'editor' | 'viewer')}>
                      <option value="admin">Admin — can manage members and billing</option>
                      <option value="editor">Editor — can edit and publish</option>
                      <option value="viewer">Viewer — can only view</option>
                    </select>
                  </div>
                  <div>
                    <label className="label" htmlFor={`cap-${m.email}`}>Weekly cap (minutes, blank = no cap)</label>
                    <div className="flex gap-2">
                      <input id={`cap-${m.email}`} type="number" min={0} className="input w-28" value={capDrafts[m.email] ?? ''} disabled={busy} onChange={(e) => setCapDrafts((prev) => ({ ...prev, [m.email]: e.target.value }))} />
                      <button type="button" className="btn-primary" disabled={busy} onClick={() => doSetCap(m)}>Set cap</button>
                    </div>
                  </div>
                  <label className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={m.can_post_social} disabled={busy} onChange={(e) => doSetPosting(m, e.target.checked)} />
                    Can post to social accounts
                  </label>
                  <button type="button" className="rounded-lg border border-red-500/40 px-3 py-1.5 text-sm text-red-300 hover:bg-red-500/10 disabled:opacity-50" disabled={busy} onClick={() => doRemoveMember(m)}>
                    Remove
                  </button>
                </div>
              )}
              {isAdmin && !canManage(m) && m.role === 'owner' && (
                <p className="mt-2 text-xs text-[var(--ss-faint)]">The owner’s role cannot be changed here — use transfer below to move ownership.</p>
              )}
            </li>
          ))}
        </ul>
        {myRole && <p className="mt-3 text-xs text-[var(--ss-faint)]">You are a {myRole} in this workspace.</p>}
      </section>

      {/* Connected accounts (§5.6 / §11.5, team workspaces only):
          the workspace's own shared accounts. A team project
          publishes through these — never through a member's personal
          account. Any member may read the list; only Owner/Admin may
          connect or disconnect. Loaded on demand, never on page load. */}
      {ws.kind === 'team' && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Connected accounts</h2>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            The accounts this workspace publishes from. When a member publishes a clip from a project in this workspace, it goes to the account connected here — never to that member&apos;s personal account. Only the owner and admins can connect or disconnect an account.
          </p>
          <button type="button" className="mt-3 text-sm font-semibold hover:underline" onClick={toggleWsConnections}>
            {wsConnsOpen ? 'Hide connected accounts' : 'Show connected accounts'}
          </button>
          {wsConnsOpen && (
            <div className="mt-3">
              {wsConnError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{wsConnError}</p>}
              {wsConnMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{wsConnMessage}</p>}
              {!wsConns && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
              {wsConns?.map((c) => (
                <div key={c.provider} className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold">{c.label}</span>
                    {c.status === 'connected' ? (
                      <span className="rounded-lg bg-green-500/15 px-3 py-1 text-xs text-green-300">Connected{c.account_name ? ` — ${c.account_name}` : ''}</span>
                    ) : (
                      <span className="rounded-lg bg-[var(--ss-raised)] px-3 py-1 text-xs text-[var(--ss-muted)]">Not connected</span>
                    )}
                  </div>
                  {c.status === 'connected' && c.shared_by && (
                    <p className="mt-1 text-xs text-[var(--ss-faint)]">Connected by {c.shared_by}{c.connected_at ? ` on ${new Date(c.connected_at).toLocaleDateString()}` : ''}.</p>
                  )}
                  {c.status === 'connected' ? (
                    isAdmin ? (
                      <button className="btn-outline mt-3" onClick={() => disconnectWsConnection(c.provider, c.label)} disabled={wsConnBusy}>Disconnect {c.label}</button>
                    ) : (
                      <p className="mt-2 text-xs text-[var(--ss-faint)]">Only the owner and admins can disconnect this account.</p>
                    )
                  ) : isAdmin ? (
                    c.provider === 'youtube' ? (
                      <>
                        {!wsYtAuthUrl ? (
                          <button className="btn-brand mt-3" onClick={startWsYoutubeConnect} disabled={wsConnBusy}>{wsConnBusy ? 'Starting…' : 'Connect YouTube'}</button>
                        ) : (
                          <div className="mt-3">
                            <a href={wsYtAuthUrl} target="_blank" rel="noreferrer" className="text-sm font-semibold text-brand underline">Open Google sign-in for YouTube</a>
                            <p className="mt-2 text-xs text-[var(--ss-faint)]">Sign in with the Google account of the YouTube channel this workspace should publish to. Google then sends you to a page that won&apos;t load — copy the code from that page&apos;s address bar and paste it below. The channel belongs to the workspace afterwards, and every member publishes through it.</p>
                            <label className="field-label mt-3" htmlFor="ws-yt-code">Code from Google</label>
                            <input id="ws-yt-code" className="field" value={wsYtCode} onChange={(e) => setWsYtCode(e.target.value)} placeholder="Paste the code here" autoComplete="off" />
                            <div className="mt-3 flex gap-2">
                              <button className="btn-brand" onClick={finishWsYoutubeConnect} disabled={wsConnBusy}>{wsConnBusy ? 'Connecting…' : 'Finish connecting'}</button>
                              <button className="btn-outline" onClick={() => { setWsYtAuthUrl(''); setWsYtCode(''); }}>Cancel</button>
                            </div>
                          </div>
                        )}
                      </>
                    ) : c.provider === 'instagram' || c.provider === 'facebook' ? (
                      <div className="mt-3">
                        <p className="text-sm text-[var(--ss-muted)]">
                          {c.provider === 'instagram'
                            ? 'Instagram needs a professional account (Business or Creator) linked to a Facebook Page. In the Instagram app: Settings → Accounts Centre → Pages, and link the Page. Then connect below and pick that Page.'
                            : 'Facebook Reels post to a Page you manage — never to a personal profile. Connect below and pick the Page to post from.'}
                        </p>
                        {wsMetaPages.length > 0 && wsMetaProvider === c.provider ? (
                          <div className="mt-3">
                            <label className="field-label" htmlFor={`ws-meta-page-${c.provider}`}>Pick the Page to publish from</label>
                            <select id={`ws-meta-page-${c.provider}`} className="field" value={wsMetaPageId} onChange={(e) => setWsMetaPageId(e.target.value)}>
                              <option value="">Choose a Page…</option>
                              {wsMetaPages.map((p) => (
                                <option key={p.id} value={p.id}>{p.name}{p.has_instagram ? '' : ' (no Instagram account linked)'}</option>
                              ))}
                            </select>
                            {c.provider === 'instagram' && <p className="mt-2 text-xs text-[var(--ss-faint)]">Only Pages with a linked Instagram professional account can publish Reels. If your Page is missing here, link the account in Meta Accounts Center first.</p>}
                            <div className="mt-3 flex gap-2">
                              <button className="btn-brand" onClick={finishWsMetaSelectPage} disabled={wsConnBusy || !wsMetaPageId}>{wsConnBusy ? 'Connecting…' : 'Connect this Page'}</button>
                              <button className="btn-outline" onClick={() => { setWsMetaPages([]); setWsMetaPageId(''); }}>Cancel</button>
                            </div>
                          </div>
                        ) : (
                          <button className="btn-brand mt-3" onClick={() => startWsMetaConnect(c.provider as 'instagram' | 'facebook')} disabled={wsConnBusy}>{wsConnBusy ? 'Starting…' : c.provider === 'instagram' ? 'Connect Instagram' : 'Connect Facebook'}</button>
                        )}
                      </div>
                    ) : c.provider === 'tiktok' ? (
                      <div className="mt-3">
                        <p className="text-sm text-[var(--ss-muted)]">Connect the TikTok account this workspace should post to. ShortSage uses this connection only to upload clips a member chooses — we never post anything else.</p>
                        {!wsTtAuthUrl ? (
                          <button className="btn-brand mt-3" onClick={startWsTiktokConnect} disabled={wsConnBusy}>{wsConnBusy ? 'Starting…' : 'Connect TikTok'}</button>
                        ) : (
                          <div className="mt-3">
                            <a href={wsTtAuthUrl} target="_blank" rel="noreferrer" className="text-sm font-semibold text-brand underline">Open TikTok sign-in</a>
                            <p className="mt-2 text-xs text-[var(--ss-faint)]">Sign in with the TikTok account for this workspace. TikTok then sends you to a page that won&apos;t load — copy the code from that page&apos;s address bar and paste it below.</p>
                            <label className="field-label mt-3" htmlFor="ws-tt-code">Code from TikTok</label>
                            <input id="ws-tt-code" className="field" value={wsTtCode} onChange={(e) => setWsTtCode(e.target.value)} placeholder="Paste the code here" autoComplete="off" />
                            <div className="mt-3 flex gap-2">
                              <button className="btn-brand" onClick={finishWsTiktokConnect} disabled={wsConnBusy}>{wsConnBusy ? 'Connecting…' : 'Finish connecting'}</button>
                              <button className="btn-outline" onClick={() => { setWsTtAuthUrl(''); setWsTtCode(''); }}>Cancel</button>
                            </div>
                          </div>
                        )}
                      </div>
                    ) : (
                      <p className="mt-2 text-sm text-[var(--ss-muted)]">{c.setup_note || 'Not available yet.'}</p>
                    )
                  ) : (
                    <p className="mt-2 text-xs text-[var(--ss-faint)]">Only the owner and admins can connect an account.</p>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* Invites — Owner/Admin only. */}
      {isAdmin && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Invite member</h2>
          <div className="mt-3 grid gap-3 sm:grid-cols-3">
            <div>
              <label className="label" htmlFor="invite-email">Email</label>
              <input id="invite-email" type="email" className="input" value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)} placeholder="name@example.com" autoComplete="off" />
            </div>
            <div>
              <label className="label" htmlFor="invite-role">Role</label>
              <select id="invite-role" className="input" value={inviteRole} onChange={(e) => setInviteRole(e.target.value as 'admin' | 'editor' | 'viewer')}>
                <option value="admin">{ROLE_LABELS.admin}</option>
                <option value="editor">{ROLE_LABELS.editor}</option>
                <option value="viewer">{ROLE_LABELS.viewer}</option>
              </select>
            </div>
            <div className="flex items-end pb-2">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={inviteCanPost} onChange={(e) => setInviteCanPost(e.target.checked)} />
                Can post to social accounts
              </label>
            </div>
          </div>
          <button type="button" className="btn-primary mt-3" disabled={busy} onClick={doInvite}>
            {busy ? 'Sending…' : 'Invite member'}
          </button>

          <div className="mt-6">
            <button type="button" className="text-sm font-semibold hover:underline" onClick={toggleInvites}>
              {invitesOpen ? 'Hide pending invites' : `Show pending invites (${detail.pending_invites})`}
            </button>
            {invitesOpen && (
              <div className="mt-3">
                {invites === null && <p className="text-sm text-[var(--ss-muted)]">Loading…</p>}
                {invites !== null && invites.length === 0 && <p className="text-sm text-[var(--ss-muted)]">No pending invites.</p>}
                {invites !== null && invites.length > 0 && (
                  <ul className="space-y-2">
                    {invites.map((inv) => (
                      <li key={inv.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                        <span>
                          <span className="font-semibold">{inv.email}</span>
                          {' · '}{inv.role}
                          {inv.can_post_social && ' · can post'}
                          {' · '}expires {inv.expires_at ? new Date(inv.expires_at).toLocaleDateString() : '—'}
                        </span>
                        <span className="flex gap-2">
                          <button type="button" className="btn-primary px-3 py-1 text-xs" disabled={busy} onClick={() => doResendInvite(inv.id)}>Resend</button>
                          <button type="button" className="rounded-lg border border-red-500/40 px-3 py-1 text-xs text-red-300 hover:bg-red-500/10 disabled:opacity-50" disabled={busy} onClick={() => doRevokeInvite(inv.id)}>Revoke</button>
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </div>
        </section>
      )}

      {/* Projects in this workspace + share links. */}
      <section className="card mt-6 p-5">
        <h2 className="section-title">Projects ({projects.length})</h2>
        {/* Upload entry: the video lands in THIS workspace (the
            dashboard upload form targets the stored active
            workspace). Viewers never see it — only Editors and
            above can upload into a workspace, and the server
            enforces that on POST /api/upload. No new API call: the
            button only writes localStorage and navigates. */}
        {detail && detail.workspace.my_role !== 'viewer' && (
          <div className="mt-4">
            <button
              type="button"
              className="btn-brand"
              onClick={() => { setActiveWorkspaceId(id); router.push('/dashboard#upload'); }}
            >
              Upload a video to this workspace
            </button>
            <p className="mt-2 text-xs text-[var(--ss-muted)]">The video is uploaded into this workspace, on the workspace owner&apos;s plan and storage.</p>
          </div>
        )}
        {projects.length === 0 && (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No projects in this workspace yet.</p>
        )}
        {projects.length > 0 && (
          <ul className="mt-4 space-y-4">
            {projects.map((p) => (
              <li key={p.id} className="rounded-lg border border-[var(--ss-line)] p-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <Link href={`/dashboard/projects/${p.id}`} className="font-semibold hover:underline">{p.name}</Link>
                  <span className="text-sm text-[var(--ss-muted)]">{p.status}</span>
                </div>
                {isAdmin && (
                  <div className="mt-3">
                    <div className="flex flex-wrap items-end gap-2">
                      <div>
                        <label className="label" htmlFor={`share-expiry-${p.id}`}>Link expires in (days, 1–30)</label>
                        <input id={`share-expiry-${p.id}`} type="number" min={1} max={30} className="input w-24" value={shareExpiry[p.id] ?? '7'} onChange={(e) => setShareExpiry((prev) => ({ ...prev, [p.id]: e.target.value }))} />
                      </div>
                      <button type="button" className="btn-primary" disabled={busy} onClick={() => doCreateShareLink(p.id)}>Create share link</button>
                      <button type="button" className="btn-ghost" onClick={() => toggleShareLinks(p.id)}>
                        {shareOpen[p.id] ? 'Hide share links' : 'Show share links'}
                      </button>
                    </div>
                    {newShareUrl[p.id] && (
                      <p className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">
                        Share link — anyone with this link can view this project. The link expires on {new Date(newShareUrl[p.id].expiresAt).toLocaleDateString()}.
                        <br />
                        <span className="break-all font-mono text-xs">{newShareUrl[p.id].url}</span>
                      </p>
                    )}
                    {shareOpen[p.id] && (
                      <div className="mt-3">
                        {!shareLinks[p.id] && <p className="text-sm text-[var(--ss-muted)]">Loading…</p>}
                        {shareLinks[p.id]?.length === 0 && <p className="text-sm text-[var(--ss-muted)]">No share links for this project yet.</p>}
                        {shareLinks[p.id]?.map((link) => (
                          <div key={link.id} className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                            <span>
                              Created {link.created_at ? new Date(link.created_at).toLocaleDateString() : '—'}
                              {' · '}expires {link.expires_at ? new Date(link.expires_at).toLocaleDateString() : '—'}
                              {' · '}{link.view_count} {link.view_count === 1 ? 'view' : 'views'}
                              {link.revoked_at && ' · revoked'}
                            </span>
                            {!link.revoked_at && (
                              <button type="button" className="rounded-lg border border-red-500/40 px-3 py-1 text-xs text-red-300 hover:bg-red-500/10 disabled:opacity-50" disabled={busy} onClick={() => doRevokeShareLink(p.id, link.id)}>
                                Revoke
                              </button>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Rename / transfer / leave / delete. */}
      {isAdmin && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Workspace settings</h2>
          <div className="mt-3">
            <label className="label" htmlFor="rename-workspace">Workspace name</label>
            <div className="flex flex-wrap gap-2">
              <input id="rename-workspace" className="input min-w-52 flex-1" value={renameName} maxLength={100} onChange={(e) => setRenameName(e.target.value)} />
              <button type="button" className="btn-primary" disabled={busy || renameName.trim() === ws.name} onClick={doRename}>Rename</button>
            </div>
          </div>
          {isOwner && (
            <div className="mt-5">
              <label className="label" htmlFor="transfer-email">Transfer ownership to (must already be an admin member)</label>
              <div className="flex flex-wrap gap-2">
                <input id="transfer-email" type="email" className="input min-w-52 flex-1" value={transferEmail} onChange={(e) => setTransferEmail(e.target.value)} placeholder="name@example.com" autoComplete="off" />
                <button type="button" className="btn-primary" disabled={busy} onClick={doTransfer}>Transfer ownership</button>
              </div>
            </div>
          )}
          <div className="mt-5 flex flex-wrap gap-2">
            {isOwner ? (
              <p className="text-sm text-[var(--ss-muted)]">Transfer ownership first. The owner cannot leave a workspace.</p>
            ) : (
              <button type="button" className="btn-ghost" disabled={busy} onClick={doLeave}>Leave workspace</button>
            )}
            {isOwner && ws.kind !== 'personal' && !confirmDelete && (
              <button type="button" className="rounded-lg border border-red-500/40 px-4 py-2 text-sm text-red-300 hover:bg-red-500/10 disabled:opacity-50" disabled={busy} onClick={() => setConfirmDelete(true)}>
                Delete workspace
              </button>
            )}
          </div>
          {isOwner && ws.kind !== 'personal' && confirmDelete && (
            <div className="mt-4 rounded-lg border border-red-500/40 bg-red-500/5 p-4">
              <p className="text-sm font-semibold">Delete this workspace? All projects, files and extra minutes in this workspace will be lost. This cannot be undone.</p>
              <div className="mt-3 flex gap-2">
                <button type="button" className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-500 disabled:opacity-50" disabled={busy} onClick={doDelete}>
                  Yes, delete this workspace
                </button>
                <button type="button" className="btn-ghost" disabled={busy} onClick={() => setConfirmDelete(false)}>Cancel</button>
              </div>
            </div>
          )}
          {isOwner && ws.kind === 'personal' && (
            <p className="mt-4 text-sm text-[var(--ss-muted)]">A personal workspace cannot be deleted.</p>
          )}
        </section>
      )}
      {!isAdmin && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Leave workspace</h2>
          <button type="button" className="btn-ghost mt-3" disabled={busy} onClick={doLeave}>Leave workspace</button>
        </section>
      )}

      <p className="mt-6">
        <Link href="/dashboard/workspaces" className="text-sm font-semibold hover:underline">Back to workspaces</Link>
      </p>
    </div>
  );
}

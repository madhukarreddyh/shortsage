'use client';
import AdminShell from '@/components/AdminShell';
import { useCallback, useEffect, useState } from 'react';
import {
  adminListPages, adminCreatePage, adminUpdatePage, adminDeletePage,
  getAdminSession, type CustomPage,
} from '@/lib/api';

type FormState = { slug: string; title: string; content: string; visible: boolean };

const EMPTY_FORM: FormState = { slug: '', title: '', content: '', visible: true };

export default function AdminPages() {
  const [pages, setPages] = useState<CustomPage[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [search, setSearch] = useState('');

  const visibleCount = pages.filter((p) => p.visible).length;
  const filteredPages = pages.filter((p) => {
    const s = search.trim().toLowerCase();
    return !s || p.slug.toLowerCase().includes(s) || p.title.toLowerCase().includes(s);
  });

  const load = useCallback(async () => {
    setError('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setPages(await adminListPages(session.token));
      setLoaded(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load pages.');
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  function startCreate() {
    setEditing('__new__');
    setForm(EMPTY_FORM);
    setMessage('');
    setError('');
  }

  function startEdit(page: CustomPage) {
    setEditing(page.slug);
    setForm({ slug: page.slug, title: page.title, content: page.content, visible: page.visible });
    setMessage('');
    setError('');
  }

  async function save() {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      if (editing === '__new__') {
        const created = await adminCreatePage(session.token, {
          slug: form.slug, title: form.title, content: form.content, visible: form.visible,
        });
        setMessage(`Page created — it is live at /${created.slug}.`);
      } else if (editing) {
        await adminUpdatePage(session.token, editing, {
          title: form.title, content: form.content, visible: form.visible,
        });
        setMessage('Page saved.');
      }
      setEditing(null);
      setForm(EMPTY_FORM);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function toggleVisible(page: CustomPage) {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminUpdatePage(session.token, page.slug, { visible: !page.visible });
      setMessage(page.visible ? `/${page.slug} is now hidden from the public site.` : `/${page.slug} is visible again.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Update failed.');
    }
    setBusy(false);
  }

  async function remove(slug: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminDeletePage(session.token, slug);
      setConfirmDelete(null);
      setMessage(`Page /${slug} deleted.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Delete failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="pages" title="Pages">
      <p className="mt-2 text-gray-400">
        Add, edit and delete pages on the public site — policy pages and any other pages.
        A new page goes live at /<span className="text-gray-200">your-slug</span> as soon as you save it.
        Slugs that clash with a built-in page (privacy, terms, dashboard, …) are reserved and cannot be used.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <div className="mt-6 grid gap-4 sm:grid-cols-3">
        {[
          { label: 'Total pages', value: pages.length },
          { label: 'Visible', value: visibleCount },
          { label: 'Hidden', value: pages.length - visibleCount },
        ].map((c) => (
          <div key={c.label} className="card p-5">
            <p className="text-2xl font-semibold tabular-nums text-white">{c.value}</p>
            <p className="mt-1 text-xs font-medium uppercase tracking-wide text-[#94A3B8]">{c.label}</p>
          </div>
        ))}
      </div>

      <section className="card mt-6 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-semibold">All pages ({pages.length})</h2>
          <div className="flex flex-wrap items-center gap-3">
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search pages…"
              aria-label="Search pages"
              className="input w-56 !py-2 text-sm"
            />
            <button className="btn-primary" onClick={startCreate} disabled={!loaded || busy || editing !== null}>+ New page</button>
          </div>
        </div>
        {!loaded ? (
          <p className="mt-4 text-sm text-gray-400">Loading pages…</p>
        ) : pages.length === 0 ? (
          <p className="mt-4 text-sm text-gray-400">No custom pages yet — create the first one above.</p>
        ) : filteredPages.length === 0 ? (
          <p className="mt-4 text-sm text-gray-400">No pages match “{search.trim()}”.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-gray-400">
                  <th className="py-2 pr-3 font-medium">Slug</th>
                  <th className="py-2 pr-3 font-medium">Title</th>
                  <th className="py-2 pr-3 font-medium">Visible</th>
                  <th className="py-2 pr-3 font-medium">Updated</th>
                  <th className="py-2 font-medium">Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredPages.map((p) => (
                  <tr key={p.slug} className="border-b border-white/5 align-top">
                    <td className="py-3 pr-3 font-mono text-xs text-violet-300">/{p.slug}</td>
                    <td className="py-3 pr-3 text-gray-200">{p.title}</td>
                    <td className="py-3 pr-3">{p.visible ? 'Yes' : 'Hidden'}</td>
                    <td className="py-3 pr-3 text-gray-400">{new Date(p.updated_at).toLocaleString()}</td>
                    <td className="py-3">
                      <div className="flex flex-wrap gap-2">
                        <button className="btn-ghost px-2 py-1 text-xs" onClick={() => startEdit(p)} disabled={busy}>Edit</button>
                        <button className="btn-ghost px-2 py-1 text-xs" onClick={() => toggleVisible(p)} disabled={busy}>
                          {p.visible ? 'Hide' : 'Show'}
                        </button>
                        {confirmDelete === p.slug ? (
                          <button className="rounded-lg border border-red-500/60 bg-red-500/15 px-2 py-1 text-xs font-semibold text-red-300" onClick={() => remove(p.slug)} disabled={busy}>
                            Confirm delete?
                          </button>
                        ) : (
                          <button className="rounded-lg border border-red-500/40 px-2 py-1 text-xs text-red-300" onClick={() => setConfirmDelete(p.slug)} disabled={busy}>Delete</button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {editing !== null && (
        <section className="card mt-6 p-5">
          <h2 className="text-lg font-semibold">{editing === '__new__' ? 'New page' : `Edit /${editing}`}</h2>
          <div className="mt-4 space-y-4">
            {editing === '__new__' && (
              <div>
                <label className="label" htmlFor="page-slug">Slug (the URL — lowercase letters, numbers and hyphens only)</label>
                <input
                  id="page-slug" className="input" value={form.slug}
                  onChange={(e) => setForm({ ...form, slug: e.target.value })}
                  placeholder="e.g. community-guidelines" autoComplete="off" disabled={busy}
                />
              </div>
            )}
            <div>
              <label className="label" htmlFor="page-title">Title</label>
              <input
                id="page-title" className="input" value={form.title}
                onChange={(e) => setForm({ ...form, title: e.target.value })}
                placeholder="Page title" autoComplete="off" disabled={busy}
              />
            </div>
            <div>
              <label className="label" htmlFor="page-content">Content</label>
              <textarea
                id="page-content" className="input min-h-[280px] font-mono text-sm" value={form.content}
                onChange={(e) => setForm({ ...form, content: e.target.value })}
                placeholder="# Heading&#10;&#10;Write the page here." disabled={busy}
              />
              <p className="mt-2 text-xs text-gray-500">
                Simple markdown works: # heading, ## sub-heading, **bold**, *italic*, - list, [link text](https://example.com).
                HTML is never rendered — anything that looks like HTML is shown as plain text.
              </p>
            </div>
            <label className="flex items-center gap-2 text-sm text-gray-300">
              <input
                type="checkbox" checked={form.visible}
                onChange={(e) => setForm({ ...form, visible: e.target.checked })} disabled={busy}
              />
              Visible on the public site (uncheck to hide it without deleting)
            </label>
            <div className="flex flex-wrap gap-3">
              <button className="btn-primary" onClick={save} disabled={busy}>{busy ? 'Saving…' : 'Save page'}</button>
              <button className="btn-ghost" onClick={() => { setEditing(null); setForm(EMPTY_FORM); }} disabled={busy}>Cancel</button>
              {editing !== '__new__' && (
                <a className="btn-ghost" href={`/${editing}`} target="_blank" rel="noopener noreferrer">View live page ↗</a>
              )}
            </div>
          </div>
        </section>
      )}
    </AdminShell>
  );
}

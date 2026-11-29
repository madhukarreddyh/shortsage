// Public page for an admin-managed custom page (see backend/app/pages.py).
// Static routes (e.g. /privacy, /terms) win over this dynamic route in
// Next.js, so built-in pages are unaffected — unknown slugs 404 here.
import { notFound } from 'next/navigation';
import { pageMeta } from '@/lib/seo';
import { renderMarkdown } from '@/lib/markdown';

const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://127.0.0.1:8000';

type CustomPage = { slug: string; title: string; content: string; updated_at: string };

export const dynamic = 'force-dynamic';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.
export const revalidate = 0;

async function loadPage(slug: string): Promise<CustomPage | null> {
  try {
    const r = await fetch(`${API}/api/pages/${encodeURIComponent(slug)}`, { cache: 'no-store' });
    if (!r.ok) return null;
    return (await r.json()) as CustomPage;
  } catch {
    return null;
  }
}

export async function generateMetadata({ params }: { params: { slug: string } }) {
  const page = await loadPage(params.slug);
  if (!page) notFound();
  return pageMeta({ title: `${page.title} | ShortSage`, description: page.title, path: `/${page.slug}` });
}

export default async function CustomPage({ params }: { params: { slug: string } }) {
  const page = await loadPage(params.slug);
  if (!page) notFound();
  return (
    <div className="mx-auto max-w-3xl px-4 py-14">
      <h1 className="text-3xl font-bold">{page.title}</h1>
      <p className="mt-2 text-sm text-gray-400">
        Last updated: {new Date(page.updated_at).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' })}
      </p>
      <div className="mt-4">{renderMarkdown(page.content)}</div>
    </div>
  );
}

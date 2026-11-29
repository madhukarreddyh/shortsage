import { pageMeta } from '@/lib/seo';
import SharePage from '@/components/SharePage';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.

/** A shared clip is public but token-gated user content, so it is
 *  noindex — the canonical is the token URL itself. */
export async function generateMetadata({ params }: { params: { token: string } }) {
  return pageMeta({
    title: 'Shared clips | ShortSage',
    description: 'Watch clips shared from ShortSage.',
    path: `/share/${params.token}`,
    noindex: true,
  });
}

export default function Page() {
  return <SharePage />;
}

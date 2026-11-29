import type { Metadata } from 'next';
import { pageMeta } from '@/lib/seo';

/** The whole admin console is noindex — it must never appear in
 *  search results. This layout covers every /handrika/* page. */
export const metadata: Metadata = pageMeta({
  title: 'ShortSage Admin',
  description: 'ShortSage admin console.',
  path: '/handrika',
  noindex: true,
});

export default function HandrikaLayout({ children }: { children: React.ReactNode }) {
  return children;
}

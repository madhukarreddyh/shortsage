import { pageMeta } from '@/lib/seo';
import DevelopersTestClient from '@/components/DevelopersTestClient';

export const metadata = pageMeta({
  title: 'API test client | ShortSage',
  description: 'Test the ShortSage public API against the real endpoints.',
  path: '/developers/test',
  noindex: true,
});

export default function Page() {
  return <DevelopersTestClient />;
}

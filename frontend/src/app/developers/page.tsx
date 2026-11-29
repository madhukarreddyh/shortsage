import { pageMeta } from '@/lib/seo';
import DevelopersPage from '@/components/DevelopersPage';

export const metadata = pageMeta({
  title: 'Developer API | ShortSage',
  description: 'Build on ShortSage: turn long videos into viral Shorts with the public API. Docs, endpoints and a test client.',
  path: '/developers',
  noindex: false,
});

export default function Page() {
  return <DevelopersPage />;
}

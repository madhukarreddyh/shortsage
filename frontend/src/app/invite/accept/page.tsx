import { pageMeta } from '@/lib/seo';
import InviteAccept from '@/components/InviteAccept';

export const metadata = pageMeta({
  title: 'Accept workspace invite | ShortSage',
  description: 'Sign in to accept your ShortSage workspace invite.',
  path: '/invite/accept',
  noindex: true,
});

export default function Page() {
  return <InviteAccept />;
}

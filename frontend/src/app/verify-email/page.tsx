import { pageMeta } from '@/lib/seo';
import VerifyEmail from '@/components/VerifyEmail';

export const metadata = pageMeta({
  title: 'Verify your email | ShortSage',
  description: 'Confirm your ShortSage email address.',
  path: '/verify-email',
  noindex: true,
});

export default function Page() {
  return <VerifyEmail />;
}

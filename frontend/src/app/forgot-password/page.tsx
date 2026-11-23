import { pageMeta } from '@/lib/seo';
import ForgotPasswordForm from '@/components/ForgotPasswordForm';

export const metadata = pageMeta({ title: 'Forgot password | ShortSage', description: 'Reset your ShortSage password with a 6-digit code sent to your email.', path: '/forgot-password', noindex: true });

export default function ForgotPasswordPage() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 text-center">
      <img src="/logo-lockup.png" alt="ShortSage" width={176} height={176} className="mx-auto w-44" />
      <div className="mt-6"><ForgotPasswordForm /></div>
    </div>
  );
}

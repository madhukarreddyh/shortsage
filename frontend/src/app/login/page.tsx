import Link from 'next/link';
import { pageMeta } from '@/lib/seo';
import AuthForm from '@/components/AuthForm';

export const metadata = pageMeta({ title: 'Log in | ShortSage', description: 'Log in to ShortSage to create Shorts from your long videos.', path: '/login', noindex: true });

export default function Login() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 text-center">
      <img src="/logo-lockup.png" alt="ShortSage" width={176} height={176} className="mx-auto w-44" />
      <h1 className="animate-fade-up mt-6 text-3xl font-bold md:text-4xl">Welcome back</h1>
      <p className="animate-fade-up-2 mt-3 text-gray-400">Log in to ShortSage to create Shorts from your long videos.</p>
      <div className="mt-8"><AuthForm mode="login" /></div>
      <p className="mt-4 text-sm text-gray-400">No account yet? <Link href="/register" className="text-violet-300 underline">Create a free account</Link> · <Link href="/forgot-password" className="text-violet-300 underline">Forgot password?</Link></p>
    </div>
  );
}

import Link from 'next/link';
import { pageMeta } from '@/lib/seo';
import AuthForm from '@/components/AuthForm';

export const metadata = pageMeta({ title: 'Create a Free ShortSage Account', description: 'Create a free ShortSage account and turn your first long video into Shorts.', path: '/register' });

export default function Register() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 text-center">
      <img src="/logo-lockup.png" alt="ShortSage" width={176} height={176} className="mx-auto w-44" />
      <h1 className="animate-fade-up mt-6 text-3xl font-bold md:text-4xl">Create a Free ShortSage Account</h1>
      <p className="animate-fade-up-2 mt-3 text-gray-400">Turn your first long video into Shorts. Free Starter plan — 30 minutes a month, no card needed.</p>
      <div className="mt-8"><AuthForm mode="register" /></div>
      <p className="mt-4 text-sm text-gray-400">Already have an account? <Link href="/login" className="text-violet-300 underline">Log in</Link></p>
    </div>
  );
}

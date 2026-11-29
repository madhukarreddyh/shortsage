'use client';
import { signOut } from '@/lib/auth';

/** Log out: clears the stored Supabase session and goes home.
 *  `icon` renders a small leading icon (the dashboard sidebar
 *  shows one; the header button does not). */
export default function SignOutButton({ className = '', icon }: { className?: string; icon?: React.ReactNode }) {
  return (
    <button type="button" className={className} onClick={() => signOut('/')}>
      {icon}
      Log out
    </button>
  );
}

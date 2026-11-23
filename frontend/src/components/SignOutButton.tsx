'use client';
import { signOut } from '@/lib/auth';

/** Log out: clears the stored Supabase session and goes home. */
export default function SignOutButton({ className = '' }: { className?: string }) {
  return (
    <button type="button" className={className} onClick={() => signOut('/')}>
      Log out
    </button>
  );
}

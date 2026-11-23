'use client';
import { useEffect } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { isSignedIn } from '@/lib/auth';

/** Sign-in gate for the dashboard. Everything behind /dashboard needs
 *  an account — without sign-in you can only explore the public pages.
 *  Not signed in? Go to /login, and come back here afterwards (?next=).
 *  The backend enforces the same rule on every user endpoint, so this
 *  is the friendly redirect, not the security boundary. */
export default function RequireAuth() {
  const router = useRouter();
  const pathname = usePathname();
  useEffect(() => {
    if (!isSignedIn()) {
      router.replace(`/login?next=${encodeURIComponent(pathname || '/dashboard')}`);
    }
  }, [router, pathname]);
  return null;
}

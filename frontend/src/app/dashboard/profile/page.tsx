'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import ProfileView, { type ProfileData } from '@/components/ProfileView';
import {
  ApiError,
  currencyForCountry,
  fetchBillingMe,
  fetchGeoCountry,
  fetchMe,
  fetchPlans,
  fetchStorage,
  fetchSubscription,
  fetchUsage,
  fetchUserCountry,
} from '@/lib/api';

/** /dashboard/profile — plan + usage. Every number comes from the
 *  server (weekly usage, subscription, storage, plans, user
 *  country). If any call fails the page says so honestly instead of
 *  showing zeros; a 401 sends the user to sign in again. */
export default function ProfilePage() {
  const router = useRouter();
  const [data, setData] = useState<ProfileData | null>(null);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const [me, usage, sub, storage, plans] = await Promise.all([
          fetchMe(),
          fetchUsage(),
          fetchSubscription(),
          fetchStorage(),
          fetchPlans(),
        ]);
        // Billing is fetched tolerantly: if it fails, the profile
        // still loads and the section says so instead of breaking
        // the whole page.
        let billing: ProfileData['billing'] = null;
        try {
          billing = await fetchBillingMe();
        } catch {
          billing = null;
        }
        // Currency comes from the server (the locked country on the
        // user record), same as the upgrade page. When it is not set
        // yet, the IP country decides; unknown IP defaults to INR.
        let currency: 'INR' | 'USD' = 'INR';
        let country: string | null = null;
        try {
          const uc = await fetchUserCountry();
          country = uc.country;
          if (uc.currency === 'INR' || uc.currency === 'USD') {
            currency = uc.currency;
          } else {
            throw new Error('no currency yet');
          }
        } catch {
          try {
            const geo = await fetchGeoCountry();
            country = geo.country;
            currency = (geo.country ? currencyForCountry(geo.country) : 'INR') as 'INR' | 'USD';
          } catch {
            /* stay on INR */
          }
        }
        setData({ me, usage, sub, storage, plans, currency, country, billing });
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          router.push('/login?next=/dashboard/profile');
          return;
        }
        setError(e instanceof Error ? e.message : 'Could not load your usage right now.');
      }
      setLoaded(true);
    })();
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, []);

  if (!loaded) {
    return (
      <div>
        <h1 className="page-title md:text-4xl">Profile</h1>
        <p className="mt-1 text-[var(--ss-muted)]">Loading…</p>
      </div>
    );
  }

  if (error || !data) {
    return (
      <div>
        <h1 className="page-title md:text-4xl">Profile</h1>
        <p className="mt-1 text-[var(--ss-muted)]">Your account, plan and usage.</p>
        <div className="surface mt-6 p-5">
          <p role="alert" className="text-sm text-red-300">Could not load your usage right now.</p>
          {error && <p className="mt-2 text-sm text-[var(--ss-muted)]">{error}</p>}
          <button className="btn-brand mt-4" onClick={() => window.location.reload()}>Try again</button>
        </div>
      </div>
    );
  }

  return <ProfileView data={data} />;
}

'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffListOffers, staffUpdateOffer, type Offer } from '@/lib/api';

/** Staff offers: view offers and change what the server allows
 *  (name, description, on/off, dates, months free, percent). The
 *  discount itself is applied server-side at order time — this page
 *  never sends an amount the checkout trusts. */
export default function StaffOffersPage() {
  const [offers, setOffers] = useState<Offer[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      setOffers(await staffListOffers());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load offers.');
    }
  }

  useEffect(() => { load(); }, []);

  async function toggle(o: Offer) {
    try {
      const updated = await staffUpdateOffer(o.id, { enabled: !o.enabled });
      setOffers((prev) => prev.map((x) => (x.id === o.id ? updated : x)));
      setMessage(`${updated.name} ${updated.enabled ? 'enabled' : 'disabled'}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    }
  }

  return (
    <StaffShell active="offers">
      <h1 className="text-xl font-semibold">Offers</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {message && <p className="mt-2 text-sm text-green-400">{message}</p>}
      <div className="mt-4 space-y-2">
        {offers.map((o) => (
          <div key={o.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <div>
              <b>{o.name}</b>
              <p className="text-white/60">{o.description}</p>
              <p className="text-white/50">{o.kind} {o.months_free ? `— ${o.months_free} month(s) free` : ''} {o.percent ? `— ${o.percent}% off` : ''} {o.ends_at ? `— ends ${new Date(o.ends_at).toLocaleString()}` : ''}</p>
            </div>
            <button onClick={() => toggle(o)} className={`rounded-lg px-3 py-1 text-sm font-semibold ${o.enabled ? 'bg-[#c9f24b] text-black' : 'border border-[#23252c]'}`}>
              {o.enabled ? 'Enabled' : 'Disabled'}
            </button>
          </div>
        ))}
        {offers.length === 0 && <p className="text-sm text-white/50">No offers yet.</p>}
      </div>
    </StaffShell>
  );
}

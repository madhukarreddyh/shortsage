'use client';
import { useEffect, useState } from 'react';
import { fetchEmergencyStatus, type EmergencyStatus } from '@/lib/api';

/** Red emergency banner shown on EVERY page while lockdown is ON.
 *  Polls the public status endpoint every 5 s. The app still opens and
 *  read-only pages keep working — this banner tells users why nothing
 *  can be changed right now, and that their work is safe.
 *  Sound is NEVER autoplayed for users: browsers block it, and an
 *  unexpected siren for every visitor would be wrong. The alarm plays
 *  only on the admin emergency page, after the admin clicks
 *  "Sound the alarm". The banner shows a speaker icon + "Alarm active"
 *  text instead. */
export default function EmergencyBanner() {
  const [status, setStatus] = useState<EmergencyStatus | null>(null);

  useEffect(() => {
    let alive = true;
    async function poll() {
      const s = await fetchEmergencyStatus();
      if (alive) setStatus(s);
    }
    void poll();
    const id = setInterval(() => void poll(), 5000);
    return () => { alive = false; clearInterval(id); };
  }, []);

  if (!status || !status.lockdown) return null;

  return (
    <div role="alert" className="sticky top-0 z-50 border-b-2 border-red-500 bg-red-600 px-4 py-3 text-white">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-2 text-sm">
        <span aria-hidden className="text-lg">🚨</span>
        <strong>Emergency lockdown — everything is paused.</strong>
        <span>Your work is safe — nothing is lost. {status.paused_jobs > 0 ? `${status.paused_jobs} job(s) paused, will resume where they stopped.` : 'Jobs will resume where they stopped.'}</span>
        {status.reason && <span className="text-red-100">Reason: {status.reason}</span>}
        <span className="ml-auto inline-flex items-center gap-1 rounded-full bg-red-800 px-2 py-0.5 text-xs">🔊 Alarm active</span>
      </div>
    </div>
  );
}

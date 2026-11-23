'use client';
import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { cancelPublishJob, fetchMySchedule, fetchScheduleWeek, reschedulePublishJob, type PublishJob } from '@/lib/api';

/** Scheduled posts. List view on mobile, week view on desktop.
 *  Times are shown in the user's own timezone; the server stores
 *  them in UTC and posts when the time comes, even if the user is
 *  offline. A scheduled post can be cancelled or moved. */

function localDate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function mondayOf(d: Date): Date {
  const copy = new Date(d);
  const dow = (copy.getDay() + 6) % 7; // Monday = 0
  copy.setDate(copy.getDate() - dow);
  copy.setHours(0, 0, 0, 0);
  return copy;
}

function fmtWhen(iso: string, tz: string): string {
  return new Date(iso).toLocaleString(undefined, { timeZone: tz, weekday: 'short', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

const PLATFORM_LABEL: Record<string, string> = {
  youtube: 'YouTube', instagram: 'Instagram', facebook: 'Facebook', tiktok: 'TikTok',
};

export default function SchedulePage() {
  const [tz] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  const [weekStart, setWeekStart] = useState(() => mondayOf(new Date()));
  const [scheduled, setScheduled] = useState<PublishJob[]>([]);
  const [recent, setRecent] = useState<PublishJob[]>([]);
  const [days, setDays] = useState<{ date: string; jobs: PublishJob[] }[]>([]);
  const [planInfo, setPlanInfo] = useState<{ enabled: boolean; max_scheduled_posts: number | null; scheduled_count: number } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [editId, setEditId] = useState<string | null>(null);
  const [editWhen, setEditWhen] = useState('');

  const load = useCallback(async () => {
    setLoading(true); setError('');
    try {
      const [mine, week] = await Promise.all([
        fetchMySchedule(),
        fetchScheduleWeek(localDate(weekStart)),
      ]);
      setScheduled(mine.scheduled);
      setRecent(mine.recent);
      setPlanInfo({ enabled: mine.scheduler_enabled, max_scheduled_posts: mine.max_scheduled_posts, scheduled_count: mine.scheduled_count });
      setDays(week.days);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load your scheduled posts.');
    }
    setLoading(false);
  }, [weekStart]);

  useEffect(() => { load(); }, [load]);

  async function cancel(job: PublishJob) {
    setBusyId(job.id); setNotice('');
    try {
      await cancelPublishJob(job.id);
      setNotice('Scheduled post cancelled.');
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not cancel this post.'); }
    setBusyId(null);
  }

  async function reschedule(job: PublishJob) {
    if (!editWhen) { setError('Pick a new date and time first.'); return; }
    setBusyId(job.id); setNotice(''); setError('');
    try {
      await reschedulePublishJob(job.id, new Date(editWhen).toISOString(), tz);
      setNotice('Post moved.');
      setEditId(null);
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not move this post.'); }
    setBusyId(null);
  }

  function shiftWeek(delta: number) {
    const next = new Date(weekStart);
    next.setDate(next.getDate() + delta * 7);
    setWeekStart(next);
  }

  const weekLabel = `${weekStart.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })} – ${new Date(weekStart.getTime() + 6 * 86400000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}`;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Scheduled posts</h1>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          Posts go out at the time you picked, in {tz}, even if you are offline. A post is never sent twice — each scheduled post has its own idempotency key.
        </p>
        {planInfo && (
          <p className="mt-1 text-sm text-[var(--ss-muted)]">
            Plan: {planInfo.scheduled_count}{planInfo.max_scheduled_posts !== null ? ` of ${planInfo.max_scheduled_posts}` : ''} scheduled posts
            {!planInfo.enabled && ' — scheduling is not included in your plan. Upgrade to Creator or Studio Pro to schedule posts.'}
          </p>
        )}
      </div>

      {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {notice && <p role="status" className="rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{notice}</p>}

      {loading ? (
        <p className="text-sm text-[var(--ss-muted)]">Loading your schedule…</p>
      ) : !planInfo?.enabled ? (
        <div className="surface p-6">
          <p className="text-sm">Scheduling is not included in your plan.</p>
          <Link className="btn-brand mt-4 inline-block" href="/dashboard/upgrade">See plans</Link>
        </div>
      ) : scheduled.length === 0 && recent.length === 0 ? (
        <div className="surface p-6">
          <p className="text-sm">No scheduled posts yet. Open a clip and pick “Schedule for later” in the publish form to add one.</p>
          <Link className="btn-brand mt-4 inline-block" href="/dashboard#projects">Go to my projects</Link>
        </div>
      ) : (
        <>
          {/* Mobile: list view. */}
          <div className="space-y-3 md:hidden">
            {scheduled.map((j) => (
              <article key={j.id} className="surface p-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <p className="font-semibold">{PLATFORM_LABEL[j.platform] ?? j.platform} · {j.status}</p>
                    <p className="mt-1 text-sm text-[var(--ss-muted)]">{fmtWhen(j.scheduled_for ?? '', tz)}</p>
                    {j.clip_id && <p className="mt-1 text-xs text-[var(--ss-faint)]">Clip {j.clip_id.slice(0, 8)}</p>}
                  </div>
                  <span className="rounded-full border border-[var(--ss-line)] px-2 py-0.5 text-xs">{j.status}</span>
                </div>
                {editId === j.id ? (
                  <div className="mt-3 space-y-2">
                    <label className="block text-xs text-[var(--ss-muted)]">New date and time
                      <input aria-label="New scheduled date and time" type="datetime-local" className="field mt-1" value={editWhen} onChange={(e) => setEditWhen(e.target.value)} />
                    </label>
                    <div className="flex gap-2">
                      <button className="btn-brand !px-3 !py-1 text-xs" onClick={() => reschedule(j)} disabled={busyId === j.id}>{busyId === j.id ? 'Moving…' : 'Save new time'}</button>
                      <button className="btn-outline !px-3 !py-1 text-xs" onClick={() => setEditId(null)}>Cancel</button>
                    </div>
                  </div>
                ) : (
                  <div className="mt-3 flex gap-2">
                    <button className="btn-outline !px-3 !py-1 text-xs" onClick={() => { setEditId(j.id); setEditWhen(j.scheduled_for ? j.scheduled_for.slice(0, 16) : ''); }}>Reschedule</button>
                    <button className="btn-outline !px-3 !py-1 text-xs !border-red-500/50 !text-red-300" onClick={() => cancel(j)} disabled={busyId === j.id}>{busyId === j.id ? 'Cancelling…' : 'Cancel post'}</button>
                  </div>
                )}
              </article>
            ))}
          </div>

          {/* Desktop: week view. */}
          <div className="hidden md:block">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-lg font-semibold">Week of {weekLabel}</h2>
              <div className="flex gap-2">
                <button className="btn-outline !px-3 !py-1 text-xs" onClick={() => shiftWeek(-1)}>← Previous week</button>
                <button className="btn-outline !px-3 !py-1 text-xs" onClick={() => setWeekStart(mondayOf(new Date()))}>This week</button>
                <button className="btn-outline !px-3 !py-1 text-xs" onClick={() => shiftWeek(1)}>Next week →</button>
              </div>
            </div>
            <div className="grid grid-cols-7 gap-2">
              {days.map((d) => (
                <div key={d.date} className="min-h-32 rounded-lg border border-[var(--ss-line)] p-2">
                  <p className="text-xs font-semibold text-[var(--ss-muted)]">
                    {new Date(`${d.date}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })}
                  </p>
                  <div className="mt-2 space-y-2">
                    {d.jobs.map((j) => (
                      <div key={j.id} className="rounded-md border border-[var(--ss-line)] bg-[var(--ss-raised)] p-2 text-xs">
                        <p className="font-semibold">{PLATFORM_LABEL[j.platform] ?? j.platform}</p>
                        <p className="text-[var(--ss-muted)]">{j.scheduled_for ? new Date(j.scheduled_for).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : ''}</p>
                        <p className="text-[var(--ss-faint)]">{j.status}</p>
                        {j.status === 'scheduled' && (
                          <div className="mt-1 flex gap-1">
                            <button className="underline" onClick={() => { setEditId(j.id); setEditWhen(j.scheduled_for ? j.scheduled_for.slice(0, 16) : ''); }}>Move</button>
                            <button className="underline" onClick={() => cancel(j)} disabled={busyId === j.id}>Cancel</button>
                          </div>
                        )}
                        {editId === j.id && (
                          <div className="mt-2 space-y-1">
                            <input aria-label="New scheduled date and time" type="datetime-local" className="field !px-2 !py-1 text-xs" value={editWhen} onChange={(e) => setEditWhen(e.target.value)} />
                            <button className="btn-brand !px-2 !py-1 text-xs" onClick={() => reschedule(j)} disabled={busyId === j.id}>{busyId === j.id ? 'Moving…' : 'Save'}</button>
                          </div>
                        )}
                      </div>
                    ))}
                    {d.jobs.length === 0 && <p className="text-xs text-[var(--ss-faint)]">Nothing scheduled</p>}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {recent.length > 0 && (
            <div>
              <h2 className="text-lg font-semibold">Recently posted</h2>
              <ul className="mt-2 space-y-1 text-sm">
                {recent.map((j) => (
                  <li key={j.id} className="flex flex-wrap gap-2">
                    <span>{PLATFORM_LABEL[j.platform] ?? j.platform}</span>
                    <span className="text-[var(--ss-muted)]">{j.status}</span>
                    {j.platform_url && <a className="underline" href={j.platform_url} target="_blank" rel="noreferrer">View the post</a>}
                    {j.error_message && <span className="text-red-300">{j.error_message}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}

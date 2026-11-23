'use client';
import AdminShell from '@/components/AdminShell';
import { useCallback, useEffect, useState } from 'react';
import { ShieldAlert } from 'lucide-react';
import {
  fetchAnticheat, fetchAnticheatEvents, fetchAnticheatSettings, adminUnblockIdentity,
  adminUpdateAnticheatSettings,
  getAdminSession, type AnticheatSummary, type AnticheatEvent,
} from '@/lib/api';

const RULE_LABELS: Record<string, string> = {
  failed_login: 'Repeated failed logins',
  failed_admin_login: 'Repeated failed admin logins',
  rapid_register: 'Many registrations in 24h',
  referral_abuse: 'Referral abuse attempt',
  rate_limit_burst: 'Rate-limit (429) burst',
  plan_limit_exceeded: 'Upload past the plan limit',
  multi_account_device: 'Second account on one device',
};

function ruleLabel(rule: string): string {
  return RULE_LABELS[rule] ?? rule;
}

function fmtTime(ts: number): string {
  return new Date(ts * 1000).toLocaleString();
}

export default function AdminAnticheat() {
  const [summary, setSummary] = useState<AnticheatSummary | null>(null);
  const [events, setEvents] = useState<AnticheatEvent[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  // Auto-ban threshold (Part 6): temp blocks before an email
  // identity auto-bans. Loaded from the server, saved back to it.
  const [threshold, setThreshold] = useState(3);
  const [thresholdMin, setThresholdMin] = useState(1);
  const [thresholdMax, setThresholdMax] = useState(10);
  const [thresholdLoaded, setThresholdLoaded] = useState(false);

  const load = useCallback(async () => {
    setError('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const [s, ev, settings] = await Promise.all([
        fetchAnticheat(session.token),
        fetchAnticheatEvents(session.token, 50),
        fetchAnticheatSettings(session.token),
      ]);
      setSummary(s);
      setEvents(ev);
      setThreshold(settings.auto_ban_after_blocks);
      setThresholdMin(settings.min);
      setThresholdMax(settings.max);
      setThresholdLoaded(true);
      setLoaded(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load anti-cheat data.');
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function unblock(identity: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const detail = await adminUnblockIdentity(session.token, identity);
      setMessage(detail);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unblock failed.');
    }
    setBusy(false);
  }

  async function saveThreshold() {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const saved = await adminUpdateAnticheatSettings(session.token, threshold);
      setThreshold(saved.auto_ban_after_blocks);
      setMessage(`Auto-ban threshold saved: an account auto-bans after ${saved.auto_ban_after_blocks} temporary block${saved.auto_ban_after_blocks === 1 ? '' : 's'}.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the threshold.');
    }
    setBusy(false);
  }

  const totals = summary?.totals ?? { events_total: 0, events_today: 0, flagged: 0, active_blocks: 0 };

  return (
    <AdminShell active="anticheat" title="Anti-cheat">
      <div className="mt-2 flex gap-3 rounded-xl border border-[#F59E0B]/30 bg-[#F59E0B]/5 p-4">
        <ShieldAlert size={20} className="mt-0.5 shrink-0 text-[#F59E0B]" />
        <p className="text-sm leading-relaxed text-gray-300">
          Abuse signals, flagged identities and temporary blocks. Scores are heuristics for a human to review —
          <strong className="text-white"> not verdicts</strong>. A score of 50+ flags an identity for review; 100+ auto-blocks it for
          1 hour only. IP signals can only flag, never block. After {summary?.auto_ban_after_blocks ?? threshold} temporary blocks an
          email account auto-bans (reason: repeated violations) — unban it from the Users page. Permanent action other than that
          auto-ban is always your decision, never automatic.
        </p>
      </div>

      <section className="card mt-6 p-5">
        <h2 className="text-lg font-semibold">Auto-ban threshold</h2>
        <p className="mt-1 text-sm text-gray-400">
          How many temporary blocks an email account gets before it auto-bans. The first blocks still last 1 hour each — nothing
          changes until the threshold is reached. Saved on the server, effective immediately for the next block.
        </p>
        <div className="mt-4 flex flex-wrap items-end gap-3">
          <div>
            <label className="label" htmlFor="auto-ban-threshold">Temporary blocks before auto-ban ({thresholdMin}–{thresholdMax})</label>
            <input
              id="auto-ban-threshold"
              className="input w-24"
              type="number"
              min={thresholdMin}
              max={thresholdMax}
              value={thresholdLoaded ? threshold : ''}
              onChange={(e) => setThreshold(Number(e.target.value))}
              disabled={!thresholdLoaded || busy}
            />
          </div>
          <button className="btn-primary" onClick={saveThreshold} disabled={!thresholdLoaded || busy || threshold < thresholdMin || threshold > thresholdMax}>
            Save threshold
          </button>
        </div>
      </section>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {[
          { label: 'Events today', value: totals.events_today },
          { label: 'Flagged for review', value: totals.flagged },
          { label: 'Active blocks', value: totals.active_blocks },
          { label: 'Total events', value: totals.events_total },
        ].map((c) => (
          <div key={c.label} className="card p-5">
            <p className="text-2xl font-semibold tabular-nums text-white">{c.value}</p>
            <p className="mt-1 text-xs font-medium uppercase tracking-wide text-[#94A3B8]">{c.label}</p>
          </div>
        ))}
      </div>

      <section className="card mt-6 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-semibold">Active blocks ({summary?.active_blocks.length ?? 0})</h2>
          <button className="btn-ghost" onClick={load} disabled={busy}>Refresh</button>
        </div>
        {!loaded ? (
          <p className="mt-4 text-sm text-gray-400">Loading…</p>
        ) : (summary?.active_blocks.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-gray-400">No one is blocked right now.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-gray-400">
                  <th className="py-2 pr-3 font-medium">Identity</th>
                  <th className="py-2 pr-3 font-medium">Score</th>
                  <th className="py-2 pr-3 font-medium">Blocked until</th>
                  <th className="py-2 font-medium">Action</th>
                </tr>
              </thead>
              <tbody>
                {summary?.active_blocks.map((b) => (
                  <tr key={b.identity} className="border-b border-white/5">
                    <td className="py-3 pr-3 font-mono text-xs">{b.identity}</td>
                    <td className="py-3 pr-3">{b.score}</td>
                    <td className="py-3 pr-3 text-gray-400">{b.blocked_until_iso}</td>
                    <td className="py-3">
                      <button className="btn-primary px-3 py-1 text-xs" onClick={() => unblock(b.identity)} disabled={busy}>
                        Unblock
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-lg font-semibold">Flagged for review ({summary?.flagged.length ?? 0})</h2>
        {!loaded ? (
          <p className="mt-4 text-sm text-gray-400">Loading…</p>
        ) : (summary?.flagged.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-gray-400">Nothing flagged. A flag means &ldquo;look at this&rdquo; — it is not proof of abuse.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-gray-400">
                  <th className="py-2 pr-3 font-medium">Identity</th>
                  <th className="py-2 pr-3 font-medium">Score</th>
                  <th className="py-2 pr-3 font-medium">Signals</th>
                  <th className="py-2 font-medium">Blocked</th>
                </tr>
              </thead>
              <tbody>
                {summary?.flagged.map((f) => (
                  <tr key={f.identity} className="border-b border-white/5">
                    <td className="py-3 pr-3 font-mono text-xs">{f.identity}</td>
                    <td className="py-3 pr-3">{f.score}</td>
                    <td className="py-3 pr-3 text-gray-400">{f.flags.map(ruleLabel).join(', ')}</td>
                    <td className="py-3">{f.blocked_until ? `Until ${fmtTime(f.blocked_until)}` : 'No'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-lg font-semibold">Recent events ({events.length})</h2>
        {!loaded ? (
          <p className="mt-4 text-sm text-gray-400">Loading…</p>
        ) : events.length === 0 ? (
          <p className="mt-4 text-sm text-gray-400">No anti-cheat events recorded yet.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-gray-400">
                  <th className="py-2 pr-3 font-medium">Time</th>
                  <th className="py-2 pr-3 font-medium">Signal</th>
                  <th className="py-2 pr-3 font-medium">Identity</th>
                  <th className="py-2 font-medium">Detail</th>
                </tr>
              </thead>
              <tbody>
                {events.map((e, i) => (
                  <tr key={`${e.ts}-${i}`} className="border-b border-white/5 align-top">
                    <td className="whitespace-nowrap py-3 pr-3 text-gray-400">{fmtTime(e.ts)}</td>
                    <td className="py-3 pr-3">{ruleLabel(e.rule)}</td>
                    <td className="py-3 pr-3 font-mono text-xs">{e.identity}</td>
                    <td className="py-3 text-gray-400">{e.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AdminShell>
  );
}

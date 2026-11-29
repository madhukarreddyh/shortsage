'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffComplaints, adminStaffComplaintReply, adminStaffComplaintResolve, type StaffComplaint } from '@/lib/api';

/** Admin staff complaints: reply to a member's complaint and
 *  resolve it with a resolution note. */
export default function AdminStaffComplaints() {
  const [complaints, setComplaints] = useState<StaffComplaint[]>([]);
  const [filter, setFilter] = useState('');
  const [reply, setReply] = useState<Record<string, string>>({});
  const [resolution, setResolution] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await adminStaffComplaints(filter || undefined);
      setComplaints(d.complaints);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load complaints.');
    }
  }

  useEffect(() => { load(); }, [filter]);

  async function sendReply(id: string) {
    const text = (reply[id] || '').trim();
    if (!text) return;
    try {
      await adminStaffComplaintReply(id, text);
      setReply((r) => ({ ...r, [id]: '' }));
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send the reply.');
    }
  }

  async function resolve(id: string) {
    const text = (resolution[id] || '').trim();
    if (!text) { setError('Write a resolution before resolving.'); return; }
    try {
      await adminStaffComplaintResolve(id, text);
      setMessage('Complaint resolved.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not resolve.');
    }
  }

  return (
    <AdminShell active="staff-complaints" title="Staff complaints" description="Complaints raised by staff members.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="mb-4 flex gap-2">
        {['', 'open', 'in_progress', 'resolved'].map((f) => (
          <button key={f} onClick={() => setFilter(f)} className={`rounded-lg px-3 py-1 text-sm ${filter === f ? 'bg-[#c9f24b] text-black font-semibold' : 'border border-[#23252c]'}`}>
            {f === '' ? 'All' : f}
          </button>
        ))}
      </div>
      <div className="space-y-3">
        {complaints.map((c) => (
          <div key={c.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-4 text-sm">
            <b>{c.subject}</b> — {c.name} ({c.email}) — <b>{c.status}</b>
            <p className="text-white/70">{c.message}</p>
            {c.resolution && <p className="text-green-400">Resolved: {c.resolution}</p>}
            <div className="mt-2 space-y-1">
              {c.replies.map((r, i) => (
                <p key={i} className="text-white/60"><b>{r.by} ({r.role}):</b> {r.text}</p>
              ))}
            </div>
            {c.status !== 'resolved' && (
              <div className="mt-2 flex flex-col gap-2">
                <div className="flex gap-2">
                  <input className="min-w-0 flex-1 rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-1" placeholder="Reply..." value={reply[c.id] || ''} onChange={(e) => setReply((r) => ({ ...r, [c.id]: e.target.value }))} />
                  <button onClick={() => sendReply(c.id)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 font-semibold">Reply</button>
                </div>
                <div className="flex gap-2">
                  <input className="min-w-0 flex-1 rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-1" placeholder="Resolution..." value={resolution[c.id] || ''} onChange={(e) => setResolution((r) => ({ ...r, [c.id]: e.target.value }))} />
                  <button onClick={() => resolve(c.id)} className="rounded-lg border border-[#23252c] px-3 py-1">Resolve</button>
                </div>
              </div>
            )}
          </div>
        ))}
        {complaints.length === 0 && <p className="text-sm text-white/50">No complaints yet.</p>}
      </div>
    </AdminShell>
  );
}

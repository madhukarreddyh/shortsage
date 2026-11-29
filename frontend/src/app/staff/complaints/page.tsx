'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffCreateComplaint, staffMyComplaints, staffReplyComplaint, type StaffComplaint } from '@/lib/api';

/** Staff complaints: raise one, reply to your own, see the admin's
 *  replies and the resolution. */
export default function StaffComplaintsPage() {
  const [complaints, setComplaints] = useState<StaffComplaint[]>([]);
  const [subject, setSubject] = useState('');
  const [message, setMessage] = useState('');
  const [reply, setReply] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [note, setNote] = useState('');

  async function load() {
    try {
      const d = await staffMyComplaints();
      setComplaints(d.complaints);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load complaints.');
    }
  }

  useEffect(() => { load(); }, []);

  async function submit() {
    setError(''); setNote('');
    try {
      await staffCreateComplaint({ subject, message });
      setNote('Complaint raised.');
      setSubject(''); setMessage('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not raise the complaint.');
    }
  }

  async function sendReply(id: string) {
    const text = (reply[id] || '').trim();
    if (!text) return;
    try {
      await staffReplyComplaint(id, text);
      setReply((r) => ({ ...r, [id]: '' }));
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send the reply.');
    }
  }

  return (
    <StaffShell active="complaints">
      <h1 className="text-xl font-semibold">Complaints</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {note && <p className="mt-2 text-sm text-green-400">{note}</p>}
      <div className="mt-4 flex flex-col gap-3 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
        <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Subject" value={subject} onChange={(e) => setSubject(e.target.value)} />
        <textarea className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" rows={3} placeholder="Describe the problem (at least 10 characters)" value={message} onChange={(e) => setMessage(e.target.value)} />
        <button onClick={submit} disabled={!subject.trim() || message.trim().length < 10} className="self-start rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Raise complaint</button>
      </div>
      <div className="mt-4 space-y-3">
        {complaints.map((c) => (
          <div key={c.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <b>{c.subject}</b> — {c.status}
            <p className="text-white/70">{c.message}</p>
            {c.resolution && <p className="text-green-400">Resolved: {c.resolution}</p>}
            <div className="mt-2 space-y-1">
              {c.replies.map((r, i) => (
                <p key={i} className="text-white/60"><b>{r.by} ({r.role}):</b> {r.text}</p>
              ))}
            </div>
            {c.status !== 'resolved' && (
              <div className="mt-2 flex gap-2">
                <input className="min-w-0 flex-1 rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Reply..." value={reply[c.id] || ''} onChange={(e) => setReply((r) => ({ ...r, [c.id]: e.target.value }))} />
                <button onClick={() => sendReply(c.id)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold">Send</button>
              </div>
            )}
          </div>
        ))}
        {complaints.length === 0 && <p className="text-sm text-white/50">No complaints yet.</p>}
      </div>
    </StaffShell>
  );
}

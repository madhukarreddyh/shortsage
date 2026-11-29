'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffSalaries, adminStaffSetSalary, adminStaffMarkSalaryPaid, type StaffSalary } from '@/lib/api';

/** Admin staff salary: set a member's monthly salary, mark it
 *  paid, and see every record. */
export default function AdminStaffSalary() {
  const [salaries, setSalaries] = useState<StaffSalary[]>([]);
  const [email, setEmail] = useState('');
  const [month, setMonth] = useState(new Date().toISOString().slice(0, 7));
  const [amount, setAmount] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await adminStaffSalaries();
      setSalaries(d.salaries);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load salaries.');
    }
  }

  useEffect(() => { load(); }, []);

  async function setSalary() {
    setError(''); setMessage('');
    try {
      await adminStaffSetSalary(email, month, parseFloat(amount));
      setMessage(`Salary set for ${email} (${month}).`);
      setEmail(''); setAmount('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not set the salary.');
    }
  }

  async function markPaid(s: StaffSalary) {
    setError(''); setMessage('');
    try {
      await adminStaffMarkSalaryPaid(s.id, new Date().toISOString().slice(0, 10));
      setMessage(`Marked paid for ${s.email} (${s.month}).`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not mark paid.');
    }
  }

  return (
    <AdminShell active="staff-salary" title="Staff salary" description="Monthly salary per member.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="mb-4 flex flex-wrap gap-2 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
        <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Member email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
        <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="YYYY-MM" value={month} onChange={(e) => setMonth(e.target.value)} />
        <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Amount (INR)" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
        <button onClick={setSalary} disabled={!email || !amount} className="rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Set salary</button>
      </div>
      <div className="space-y-2">
        {salaries.map((s) => (
          <div key={s.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <div><b>{s.name}</b> <span className="text-white/60">({s.email})</span> — {s.month} — ₹{s.amount.toLocaleString('en-IN')} — {s.status}{s.paid_date ? ` (paid ${s.paid_date})` : ''}</div>
            {s.status === 'unpaid' && <button onClick={() => markPaid(s)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 font-semibold">Mark paid</button>}
          </div>
        ))}
        {salaries.length === 0 && <p className="text-sm text-white/50">No salary records yet.</p>}
      </div>
    </AdminShell>
  );
}

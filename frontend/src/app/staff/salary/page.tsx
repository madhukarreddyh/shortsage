'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffMySalary, staffPayslip, type StaffSalary } from '@/lib/api';

/** Staff salary: my monthly salary records and a payslip view.
 *  Only my own records are ever returned. */
export default function StaffSalaryPage() {
  const [salaries, setSalaries] = useState<StaffSalary[]>([]);
  const [slip, setSlip] = useState<{ name: string; email: string; month: string; amount: number; status: string; paid_date: string | null } | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    staffMySalary().then((d) => setSalaries(d.salaries)).catch((e) => setError(e instanceof Error ? e.message : 'Could not load salary.'));
  }, []);

  async function viewSlip(id: string) {
    try {
      const d = await staffPayslip(id);
      setSlip(d.payslip);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the payslip.');
    }
  }

  return (
    <StaffShell active="salary">
      <h1 className="text-xl font-semibold">Salary</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      <div className="mt-4 space-y-2">
        {salaries.map((s) => (
          <div key={s.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <div><b>{s.month}</b> — ₹{s.amount.toLocaleString('en-IN')} — {s.status}{s.paid_date ? ` (paid ${s.paid_date})` : ''}</div>
            <button onClick={() => viewSlip(s.id)} className="rounded-lg border border-[#23252c] px-3 py-1 text-sm">View payslip</button>
          </div>
        ))}
        {salaries.length === 0 && <p className="text-sm text-white/50">No salary records yet.</p>}
      </div>
      {slip && (
        <div className="mt-4 rounded-xl border border-[#23252c] bg-[#15161b] p-4 text-sm">
          <h2 className="font-semibold">Payslip — {slip.month}</h2>
          <p className="mt-2">{slip.name} ({slip.email})</p>
          <p>Amount: ₹{slip.amount.toLocaleString('en-IN')}</p>
          <p>Status: {slip.status}{slip.paid_date ? ` — paid ${slip.paid_date}` : ''}</p>
        </div>
      )}
    </StaffShell>
  );
}

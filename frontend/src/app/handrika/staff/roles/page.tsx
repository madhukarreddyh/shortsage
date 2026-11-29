'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffRoles, adminStaffCreateRole, adminStaffUpdateRole, adminStaffDeleteRole, type StaffRole } from '@/lib/api';

/** Admin staff roles: built-in roles (MD, Manager, HR, Financial
 *  Manager, Employee) cannot be deleted; custom roles can be
 *  created with any combination of permissions. */
import { STAFF_ALL_PERMISSIONS as ALL_PERMISSIONS } from '@/lib/api';

export default function AdminStaffRoles() {
  const [roles, setRoles] = useState<StaffRole[]>([]);
  const [newId, setNewId] = useState('');
  const [newName, setNewName] = useState('');
  const [newPerms, setNewPerms] = useState<string[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await adminStaffRoles();
      setRoles(d.roles);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load roles.');
    }
  }

  useEffect(() => { load(); }, []);

  async function create() {
    setError(''); setMessage('');
    try {
      await adminStaffCreateRole({ id: newId, name: newName, permissions: newPerms });
      setMessage(`Role ${newName} created.`);
      setNewId(''); setNewName(''); setNewPerms([]);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create the role.');
    }
  }

  async function togglePerm(role: StaffRole, perm: string) {
    const perms = role.permissions.includes(perm) ? role.permissions.filter((p) => p !== perm) : [...role.permissions, perm];
    try {
      const d = await adminStaffUpdateRole(role.id, { permissions: perms });
      setRoles((prev) => prev.map((r) => (r.id === role.id ? d.role : r)));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    }
  }

  async function remove(role: StaffRole) {
    if (!window.confirm(`Delete the role ${role.name}? Members using it must be moved first.`)) return;
    try {
      await adminStaffDeleteRole(role.id);
      setMessage(`Deleted ${role.name}.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete the role.');
    }
  }

  return (
    <AdminShell active="staff-roles" title="Staff roles" description="Roles decide what a staff member can do. Permissions are checked on the server for every action.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="mb-4 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
        <h2 className="font-semibold">New role</h2>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="id (e.g. support_lead)" value={newId} onChange={(e) => setNewId(e.target.value)} />
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Name" value={newName} onChange={(e) => setNewName(e.target.value)} />
          <button onClick={create} disabled={!newId || !newName} className="rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Create role</button>
        </div>
        <div className="mt-2 flex flex-wrap gap-2">
          {ALL_PERMISSIONS.map((p) => (
            <label key={p} className="flex items-center gap-1 text-xs">
              <input type="checkbox" checked={newPerms.includes(p)} onChange={() => setNewPerms((prev) => (prev.includes(p) ? prev.filter((x) => x !== p) : [...prev, p]))} /> {p}
            </label>
          ))}
        </div>
      </div>
      <div className="space-y-3">
        {roles.map((r) => (
          <div key={r.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
            <div className="flex items-center justify-between">
              <b>{r.name}</b>
              <span className="text-sm text-white/50">{r.builtin ? 'Built-in' : 'Custom'}</span>
            </div>
            <p className="text-sm text-white/60">{r.description}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {ALL_PERMISSIONS.map((p) => (
                <label key={p} className="flex items-center gap-1 text-xs">
                  <input type="checkbox" checked={r.permissions.includes(p)} onChange={() => togglePerm(r, p)} /> {p}
                </label>
              ))}
            </div>
            {!r.builtin && <button onClick={() => remove(r)} className="mt-2 rounded-lg border border-red-500/50 px-3 py-1 text-sm text-red-400">Delete role</button>}
          </div>
        ))}
      </div>
    </AdminShell>
  );
}

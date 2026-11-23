'use client';
import { useState } from 'react';

export default function ContactForm() {
  const [sent, setSent] = useState(false);
  const [name, setName] = useState(''); const [email, setEmail] = useState(''); const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');
  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !/.+@.+\..+/.test(email) || msg.trim().length < 10) { setErr('Please enter your name, a valid email, and a message of at least 10 characters.'); return; }
    setErr(''); setSent(true);
  }
  if (sent) return <p className="card mt-8 p-6 text-green-300">Thanks — your message was recorded. Email sending is wired in Phase 6 with the support inbox.</p>;
  return (
    <form onSubmit={submit} className="card mt-8 space-y-4 p-6">
      <div><label className="label" htmlFor="c-name">Name</label><input id="c-name" className="input" value={name} onChange={(e) => setName(e.target.value)} /></div>
      <div><label className="label" htmlFor="c-email">Email</label><input id="c-email" type="email" className="input" value={email} onChange={(e) => setEmail(e.target.value)} /></div>
      <div><label className="label" htmlFor="c-msg">Message</label><textarea id="c-msg" rows={5} className="input" value={msg} onChange={(e) => setMsg(e.target.value)} /></div>
      {err && <p className="text-sm text-red-400">{err}</p>}
      <button className="btn-primary" type="submit">Send message</button>
    </form>
  );
}

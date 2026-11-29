'use client';
import { useEffect, useRef, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminChatList, adminChatMessages, adminChatReply, adminChatClose, type ChatConversation, type ChatMessage } from '@/lib/api';

/** Admin live-chat inbox: every visitor conversation, reply as
 *  the admin, close it. New messages poll every 3 seconds. */
export default function AdminSupportChat() {
  const [convs, setConvs] = useState<ChatConversation[]>([]);
  const [active, setActive] = useState<ChatConversation | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const boxRef = useRef<HTMLDivElement>(null);

  async function load() {
    try {
      const d = await adminChatList();
      setConvs(d.conversations);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load chats.');
    }
  }

  useEffect(() => { load(); }, []);

  useEffect(() => {
    if (!active) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [active]);

  useEffect(() => {
    boxRef.current?.scrollTo({ top: boxRef.current.scrollHeight });
  }, [messages]);

  async function open(c: ChatConversation) {
    setActive(c);
    setMessages([]);
    try {
      const d = await adminChatMessages(c.id);
      setMessages(d.messages);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the thread.');
    }
  }

  async function send() {
    if (!draft.trim() || !active) return;
    const text = draft.trim();
    setDraft('');
    try {
      const d = await adminChatReply(active.id, text);
      setMessages((m) => [...m, d.message]);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send.');
    }
  }

  async function close() {
    if (!active) return;
    try {
      await adminChatClose(active.id);
      setMessage('Chat closed.');
      setActive(null);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not close.');
    }
  }

  return (
    <AdminShell active="support-chat" title="Live chat inbox" description="Visitor chats — reply as admin, close when done.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="grid gap-4 md:grid-cols-3">
        <div className="space-y-2">
          {convs.map((c) => (
            <button key={c.id} onClick={() => open(c)} className={`block w-full rounded-xl border p-3 text-left text-sm ${active?.id === c.id ? 'border-[#c9f24b] bg-[#15161b]' : 'border-[#23252c] bg-[#15161b]'}`}>
              <b>{c.name}</b> — {c.status}
              {c.assigned_to && <span className="text-white/50"> — with {c.assigned_to}</span>}
              <span className="block text-white/50">{new Date(c.last_message_at).toLocaleString()}</span>
            </button>
          ))}
          {convs.length === 0 && <p className="text-sm text-white/50">No chats yet.</p>}
        </div>
        <div className="md:col-span-2">
          {active ? (
            <div className="flex h-[480px] flex-col rounded-xl border border-[#23252c] bg-[#15161b]">
              <div className="flex items-center justify-between border-b border-[#23252c] px-3 py-2 text-sm">
                <b>{active.name}</b>
                <button onClick={close} className="rounded-lg border border-[#23252c] px-3 py-1">Close chat</button>
              </div>
              <div ref={boxRef} className="flex-1 space-y-2 overflow-y-auto p-3">
                {messages.map((m) => (
                  <div key={m.id} className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${m.sender === 'admin' ? 'ml-auto bg-[#c9f24b] text-black' : 'bg-[#23252c]'}`}>
                    {m.sender === 'staff' && <span className="block text-xs opacity-70">Staff ({m.sender_email})</span>}
                    {m.text}
                  </div>
                ))}
                {messages.length === 0 && <p className="text-sm text-white/50">No messages loaded yet — replies you send will appear here.</p>}
              </div>
              <div className="flex gap-2 border-t border-[#23252c] p-2">
                <input className="min-w-0 flex-1 rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Reply as admin..." value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') send(); }} />
                <button onClick={send} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold">Send</button>
              </div>
            </div>
          ) : (
            <p className="text-sm text-white/50">Pick a chat on the left.</p>
          )}
        </div>
      </div>
    </AdminShell>
  );
}

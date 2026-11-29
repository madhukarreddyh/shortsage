'use client';
import { useEffect, useRef, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffChatList, staffChatAssign, staffChatReply, staffChatMessages, type ChatConversation, type ChatMessage } from '@/lib/api';

/** Staff live-chat inbox: conversations from visitors, assign one
 *  to yourself, reply live. Messages arrive over SSE with a 3-second
 *  poll as a fallback. */
export default function StaffChatPage() {
  const [convs, setConvs] = useState<ChatConversation[]>([]);
  const [active, setActive] = useState<ChatConversation | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const lastId = useRef<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);

  async function load() {
    try {
      const d = await staffChatList();
      setConvs(d.conversations);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load chats.');
    }
  }

  useEffect(() => { load(); }, []);

  useEffect(() => {
    if (!active) return;
    // Staff messages poll every 3 seconds. (EventSource cannot send
    // the staff Bearer token, so the live SSE stream is for visitors
    // only — the staff inbox polls instead.)
    const loadMsgs = async () => {
      try {
        const d = await staffChatMessages(active.id, lastId.current ?? undefined);
        if (d.messages.length) {
          setMessages((m) => [...m, ...d.messages.filter((x) => !m.some((y) => y.id === x.id))]);
          lastId.current = d.messages[d.messages.length - 1].id;
        }
      } catch { /* keep polling */ }
    };
    loadMsgs();
    const poll = setInterval(loadMsgs, 3000);
    return () => clearInterval(poll);
  }, [active]);

  useEffect(() => {
    boxRef.current?.scrollTo({ top: boxRef.current.scrollHeight });
  }, [messages]);

  async function open(c: ChatConversation) {
    setActive(c);
    setMessages([]);
    lastId.current = null;
    try {
      const d = await staffChatMessages(c.id);
      setMessages(d.messages);
      if (d.messages.length) lastId.current = d.messages[d.messages.length - 1].id;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load messages.');
    }
  }

  async function assign() {
    if (!active) return;
    try {
      const d = await staffChatAssign(active.id);
      setActive(d.conversation);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not assign.');
    }
  }

  async function send() {
    if (!draft.trim() || !active) return;
    const text = draft.trim();
    setDraft('');
    try {
      const d = await staffChatReply(active.id, text);
      setMessages((m) => [...m, d.message]);
      lastId.current = d.message.id;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send.');
    }
  }

  return (
    <StaffShell active="chat">
      <h1 className="text-xl font-semibold">Live chat</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      <div className="mt-4 grid gap-4 md:grid-cols-3">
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
                <button onClick={assign} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 text-sm font-semibold">Assign to me</button>
              </div>
              <div ref={boxRef} className="flex-1 space-y-2 overflow-y-auto p-3">
                {messages.map((m) => (
                  <div key={m.id} className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${m.sender === 'staff' ? 'ml-auto bg-[#c9f24b] text-black' : 'bg-[#23252c]'}`}>
                    {m.sender === 'admin' && <span className="block text-xs opacity-70">Admin</span>}
                    {m.text}
                  </div>
                ))}
              </div>
              <div className="flex gap-2 border-t border-[#23252c] p-2">
                <input className="min-w-0 flex-1 rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Reply..." value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') send(); }} />
                <button onClick={send} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold">Send</button>
              </div>
            </div>
          ) : (
            <p className="text-sm text-white/50">Pick a chat on the left.</p>
          )}
        </div>
      </div>
    </StaffShell>
  );
}

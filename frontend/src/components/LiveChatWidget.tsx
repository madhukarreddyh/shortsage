'use client';
import { useEffect, useRef, useState } from 'react';
import { MessageSquare, X, Send } from 'lucide-react';
import { chatStatus, chatCreate, chatMessages, chatPost, type ChatMessage } from '@/lib/api';

/** Public live-chat widget. Shown only while the admin has chat
 *  enabled (GET /api/chat/status). Messages arrive live over SSE
 *  (server-sent events) — no refresh; a 3-second poll covers the
 *  case where the stream drops. The visitor is identified only by a
 *  random key stored in localStorage — no account needed. */
const KEY_KEY = 'shortsage-chat-key';
const CONV_KEY = 'shortsage-chat-conv';

function visitorKey(): string {
  let k = window.localStorage.getItem(KEY_KEY);
  if (!k) {
    k = `v_${Math.random().toString(36).slice(2)}${Date.now().toString(36)}`;
    window.localStorage.setItem(KEY_KEY, k);
  }
  return k;
}

export default function LiveChatWidget() {
  const [enabled, setEnabled] = useState(false);
  const [agentsOnline, setAgentsOnline] = useState(0);
  const [open, setOpen] = useState(false);
  const [convId, setConvId] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const [closed, setClosed] = useState(false);
  const lastId = useRef<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    chatStatus()
      .then((s) => { setEnabled(s.enabled); setAgentsOnline(s.agents_online); })
      .catch(() => setEnabled(false));
  }, []);

  useEffect(() => {
    if (!open || !convId) return;
    const key = visitorKey();
    let es: EventSource | null = null;
    let poll: ReturnType<typeof setInterval> | null = null;
    const load = async () => {
      try {
        const d = await chatMessages(convId, key, lastId.current ?? undefined);
        if (d.messages.length) {
          setMessages((m) => [...m, ...d.messages]);
          lastId.current = d.messages[d.messages.length - 1].id;
        }
      } catch (e) {
        if (e instanceof Error && /closed/i.test(e.message)) setClosed(true);
      }
    };
    try {
      const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
      es = new EventSource(`${API}/api/chat/${encodeURIComponent(convId)}/stream?visitor_key=${encodeURIComponent(key)}`);
      es.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data) as ChatMessage;
          setMessages((m) => (m.some((x) => x.id === msg.id) ? m : [...m, msg]));
          lastId.current = msg.id;
        } catch { /* heartbeat or malformed frame — ignore */ }
      };
      es.onerror = () => { if (!poll) poll = setInterval(load, 3000); };
    } catch { poll = setInterval(load, 3000); }
    load();
    return () => { es?.close(); if (poll) clearInterval(poll); };
  }, [open, convId]);

  useEffect(() => {
    boxRef.current?.scrollTo({ top: boxRef.current.scrollHeight });
  }, [messages]);

  if (!enabled) return null;

  async function start() {
    setError('');
    try {
      const key = visitorKey();
      const d = await chatCreate(key, name.trim() || 'Visitor');
      setConvId(d.conversation.id);
      window.localStorage.setItem(CONV_KEY, d.conversation.id);
      lastId.current = null;
      setMessages([]);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start the chat.');
    }
  }

  async function send() {
    if (!draft.trim() || !convId) return;
    const text = draft.trim();
    setDraft('');
    try {
      const d = await chatPost(convId, visitorKey(), text);
      setMessages((m) => [...m, d.message]);
      lastId.current = d.message.id;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send.');
    }
  }

  return (
    <div className="fixed bottom-4 right-4 z-50">
      {open ? (
        <div className="flex h-[420px] w-[320px] flex-col overflow-hidden rounded-xl border border-[#23252c] bg-[#15161b] text-white shadow-xl">
          <div className="flex items-center justify-between bg-[#c9f24b] text-black px-3 py-2">
            <div>
              <div className="font-semibold">Chat with support</div>
              <div className="text-xs opacity-90">{agentsOnline > 0 ? `${agentsOnline} agent${agentsOnline === 1 ? '' : 's'} online` : 'No agent online right now'}</div>
            </div>
            <button onClick={() => setOpen(false)} aria-label="Close chat"><X size={18} /></button>
          </div>
          {!convId ? (
            <div className="flex flex-1 flex-col gap-3 p-4">
              <p className="text-sm text-white/70">Ask us anything about ShortSage. No account needed.</p>
              <input
                className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm"
                placeholder="Your name (optional)"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
              <button onClick={start} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2 text-sm font-semibold">Start chat</button>
              {error && <p className="text-sm text-red-400">{error}</p>}
            </div>
          ) : (
            <>
              <div ref={boxRef} className="flex-1 space-y-2 overflow-y-auto p-3">
                {messages.map((m) => (
                  <div key={m.id} className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${m.sender === 'visitor' ? 'ml-auto bg-[#c9f24b] text-black' : 'bg-[#23252c]'}`}>
                    {m.text}
                  </div>
                ))}
                {messages.length === 0 && <p className="text-sm text-white/50">Say hello — an agent will reply here.</p>}
                {closed && <p className="text-sm text-white/50">This chat was closed by support. Start a new chat if you need more help.</p>}
              </div>
              <div className="flex gap-2 border-t border-[#23252c] p-2">
                <input
                  className="min-w-0 flex-1 rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm"
                  placeholder="Type a message..."
                  value={draft}
                  disabled={closed}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') send(); }}
                />
                <button onClick={send} disabled={closed} className="rounded-lg bg-[#c9f24b] text-black px-3 py-2" aria-label="Send">
                  <Send size={16} />
                </button>
              </div>
              {error && <p className="px-3 pb-2 text-xs text-red-400">{error}</p>}
            </>
          )}
        </div>
      ) : (
        <button
          onClick={() => setOpen(true)}
          className="flex items-center gap-2 rounded-full bg-[#c9f24b] text-black px-4 py-3 font-semibold text-black shadow-xl"
          aria-label="Chat with support"
        >
          <MessageSquare size={20} /> Chat with us
          {agentsOnline > 0 && <span className="rounded-full bg-white px-2 py-0.5 text-xs text-black">{agentsOnline} online</span>}
        </button>
      )}
    </div>
  );
}

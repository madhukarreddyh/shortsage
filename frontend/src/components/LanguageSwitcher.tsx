'use client';
import { useEffect, useState } from 'react';
import { LANGS, type Lang } from '@/lib/i18n';

export default function LanguageSwitcher({ onChange }: { onChange?: (l: Lang) => void }) {
  const [lang, setLang] = useState<Lang>('en');
  useEffect(() => {
    const v = window.localStorage.getItem('shortsage-lang');
    if (v === 'hi' || v === 'te') setLang(v);
  }, []);
  function pick(v: Lang) {
    setLang(v);
    window.localStorage.setItem('shortsage-lang', v);
    window.dispatchEvent(new CustomEvent('shortsage-lang', { detail: v }));
    onChange?.(v);
  }
  return (
    <select aria-label="Language" value={lang} onChange={(e) => pick(e.target.value as Lang)}
      className="rounded-full border border-[#33334a] bg-[#14141f] px-3 py-2 text-sm text-white">
      {LANGS.map((l) => (<option key={l.code} value={l.code}>{l.label}</option>))}
    </select>
  );
}

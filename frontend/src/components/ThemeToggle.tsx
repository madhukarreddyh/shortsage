'use client';
import { useCallback, useEffect, useState } from 'react';
import { Moon, Sun } from 'lucide-react';

/** Dark / light theme toggle. The choice is stored in localStorage
 *  under `shortsage-theme` ('dark' | 'light', default dark) and
 *  applied as a `light` class on <html> (see globals.css and the
 *  pre-paint script in layout.tsx). Works in any header — it reads
 *  the current theme from the document, so every instance stays in
 *  sync through the `shortsage-theme-change` event. */
export const THEME_KEY = 'shortsage-theme';
export type Theme = 'dark' | 'light';

function readTheme(): Theme {
  if (typeof window === 'undefined') return 'dark';
  try {
    return window.localStorage.getItem(THEME_KEY) === 'light' ? 'light' : 'dark';
  } catch {
    return 'dark';
  }
}

export function applyTheme(theme: Theme): void {
  if (typeof window === 'undefined') return;
  document.documentElement.classList.toggle('light', theme === 'light');
  try {
    window.localStorage.setItem(THEME_KEY, theme);
  } catch {
    /* private mode — the class still applies for this visit */
  }
  window.dispatchEvent(new Event('shortsage-theme-change'));
}

export function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>('dark');
  useEffect(() => {
    setTheme(readTheme());
    const sync = () => setTheme(readTheme());
    window.addEventListener('shortsage-theme-change', sync);
    window.addEventListener('storage', sync);
    return () => {
      window.removeEventListener('shortsage-theme-change', sync);
      window.removeEventListener('storage', sync);
    };
  }, []);

  const toggle = useCallback(() => {
    applyTheme(theme === 'light' ? 'dark' : 'light');
  }, [theme]);

  const toLight = theme === 'dark';
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={toLight ? 'Switch to light mode' : 'Switch to dark mode'}
      title={toLight ? 'Switch to light mode' : 'Switch to dark mode'}
      className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[var(--ss-line-strong)] text-[var(--ss-muted)] hover:bg-[var(--ss-raised)] hover:text-[var(--ss-text)]"
    >
      {toLight ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
    </button>
  );
}

export default ThemeToggle;

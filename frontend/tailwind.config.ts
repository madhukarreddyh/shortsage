import type { Config } from 'tailwindcss';

const config: Config = {
  content: ['./src/**/*.{js,ts,jsx,tsx,mdx}'],
  theme: {
    extend: {
      colors: {
        ink: '#0b0b12',
        card: '#14141f',
        accent: '#7c3aed',
        accent2: '#3b82f6',
        // ShortSage identity v2: warm neutrals + one ember action colour.
        // (accent/accent2 kept only for the pricing pages until the
        // pricing extension phase; nothing new should use them.)
        ember: '#e4572e',
        emberDeep: '#c7431f',
      },
      fontFamily: {
        sans: ['var(--font-inter)', 'Inter', 'system-ui', 'sans-serif'],
        display: ['var(--font-display)', 'Space Grotesk', 'Inter', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
};
export default config;

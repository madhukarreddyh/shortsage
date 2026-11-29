import type { Config } from 'tailwindcss';

const config: Config = {
  content: ['./src/**/*.{js,ts,jsx,tsx,mdx}'],
  theme: {
    extend: {
      colors: {
        ink: '#050505',
        card: '#15161b',
        // ShortSage identity v2: cool neutrals + ONE lime action colour.
        // accent/accent2 are kept as aliases of ember so any old
        // reference renders the brand lime, never violet/blue.
        accent: '#c9f24b',
        accent2: '#c9f24b',
        ember: '#c9f24b',
        emberDeep: '#c9f24b',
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

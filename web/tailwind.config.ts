// DFX Work design from the local dashboard (`src/agent_cli/static/design/brand.css`). Classes in `src/` keep
// their Tailwind names on purpose. Mobile-first breakpoints come from 06-web.md section 12.1.
import type { Config } from 'tailwindcss';

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    screens: { sm: '640px', md: '768px', lg: '1024px' },
    extend: {
      colors: {
        gray: {
          50: '#f6f8fc',
          100: '#eef3fa',
          200: '#dde5f0',
          300: '#c5d0de',
          400: '#8d98aa',
          500: '#5f6b7a',
          600: '#566174',
          700: '#3b4658',
          800: '#1d2a3d',
          900: '#0b1426',
          950: '#051426',
        },
        // `bg-blue-700` is the primary button (#1e6ef7, 4.55:1 with white). `text-blue-800` is link text
        // (#0b57cf, 6.4:1 on white and 6.1:1 on gray-50), so both existing uses remain WCAG AA.
        blue: {
          50: '#e6f0ff',
          100: '#d4e5ff',
          200: '#b3d1ff',
          300: '#5fa8ff',
          400: '#3d8bfa',
          500: '#1e6ef7',
          600: '#1e6ef7',
          700: '#1e6ef7',
          800: '#0b57cf',
          900: '#0a4080',
          950: '#081e3a',
        },
        // Red, amber, green, purple, and indigo stay at Tailwind defaults: DFX status colours (#16a34a,
        // #eab308, #dc2626) already match them. DFX accent red #f5516c fails AA as text and under white text.
        // The public landing page in the look of dfx.swiss (06-web.md sections 2.4a and 12.3a): navy page, deeper
        // navy footer, the accent red only for large text (4.0:1 on navy), and a darker red under white button text
        // (4.8:1).
        dfx: {
          navy: '#0a3055',
          deep: '#072440',
          panel: '#0f3a63',
          line: '#1f4c78',
          accent: '#f5516c',
          button: '#d42f4c',
          'button-hover': '#b92640',
        },
      },
      fontFamily: {
        sans: ['Inter', '-apple-system', 'BlinkMacSystemFont', '"Segoe UI"', 'Arial', 'sans-serif'],
        mono: ['"Source Code Pro"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
      borderRadius: {
        DEFAULT: '8px',
        md: '8px',
        lg: '12px',
        xl: '12px',
      },
    },
  },
  plugins: [],
} satisfies Config;

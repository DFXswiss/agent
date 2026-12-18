// DFX Work design (06-web.md section 12.3a). Classes in `src/` keep their Tailwind names on purpose. Mobile-first breakpoints come from 06-web.md section 12.1.
// The colours of an app page are tokens with a light and a dark value (`theme/tokens.ts`; ADR-906 section 10, WM-04):
// a class of a token's palette step is drawn with the token's custom property (`themeColors`), whose light value is
// the step's value below, and the two sets are base styles (`themeBase`).
import type { Config } from 'tailwindcss';
import plugin from 'tailwindcss/plugin';
import { themeBase, themeColors } from './theme/tailwind.ts';
import { BASE_BLUE, BASE_GRAY } from './theme/tokens.ts';

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    // the DFX Work widths: below `md` (860 px and less) the phone layout with the bottom navigation, from `md` the icon
    // rail up to 1100 px, from `lg` (1101 px) the full sidebar, as the prototype's shell
    screens: { sm: '640px', md: '861px', lg: '1101px' },
    extend: {
      ...themeColors(),
      colors: {
        ...themeColors().colors,
        gray: BASE_GRAY,
        // `bg-blue-700` is the primary button (#1e6ef7, 4.55:1 with white). `text-blue-800` is link text
        // (#0b57cf, 6.4:1 on white and 6.1:1 on gray-50), so both existing uses remain WCAG AA.
        blue: BASE_BLUE,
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
  plugins: [plugin(({ addBase }) => addBase(themeBase()))],
} satisfies Config;

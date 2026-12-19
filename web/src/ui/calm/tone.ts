// The five tones of calm pages (ADR-796: states in words, with a tone): the colours of a usage bar and of a summary
// figure, in the status colours of the DFX Work design (06-web.md section 12.3a, the Tailwind defaults: green-600 good,
// yellow-500 waiting, red-600 bad, the DFX blue busy, gray-400 neutral); the ring in front of a state's word is
// `TONE_RING` of `ring.tsx`. A figure is text, so it takes the dark shade of its colour that is AA on the page.
export type Tone = 'neutral' | 'good' | 'warn' | 'bad' | 'busy';

export const TONE_TEXT: Readonly<Record<Tone, string>> = {
  neutral: 'text-gray-900',
  good: 'text-green-800',
  warn: 'text-yellow-800',
  bad: 'text-red-800',
  busy: 'text-blue-800',
};

export const TONE_BAR: Readonly<Record<Tone, string>> = {
  neutral: 'bg-blue-700',
  good: 'bg-green-600',
  warn: 'bg-yellow-500',
  bad: 'bg-red-600',
  busy: 'bg-blue-700',
};

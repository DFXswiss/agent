// The five tones of calm pages (ADR-796: states in words, with a tone): the colours of a state badge, of the dot in
// front of its word, of a summary figure and of a usage bar, in the status colours of the DFX Work design (06-web.md
// section 12.3a; the badge colours are those of the task rows, each AA on its background).
export type Tone = 'neutral' | 'good' | 'warn' | 'bad' | 'busy';

export const TONE_BADGE: Readonly<Record<Tone, string>> = {
  neutral: 'bg-gray-100 text-gray-800',
  good: 'bg-green-100 text-green-900',
  warn: 'bg-amber-100 text-amber-900',
  bad: 'bg-red-100 text-red-900',
  busy: 'bg-blue-100 text-blue-900',
};

export const TONE_DOT: Readonly<Record<Tone, string>> = {
  neutral: 'bg-gray-500',
  good: 'bg-green-700',
  warn: 'bg-amber-600',
  bad: 'bg-red-700',
  busy: 'bg-blue-700 motion-safe:animate-pulse',
};

export const TONE_TEXT: Readonly<Record<Tone, string>> = {
  neutral: 'text-gray-900',
  good: 'text-green-800',
  warn: 'text-amber-800',
  bad: 'text-red-800',
  busy: 'text-blue-800',
};

export const TONE_BAR: Readonly<Record<Tone, string>> = {
  neutral: 'bg-blue-700',
  good: 'bg-green-700',
  warn: 'bg-amber-700',
  bad: 'bg-red-700',
  busy: 'bg-blue-700',
};

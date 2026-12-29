// The logo of an agent program at the start of its session (`../countdown.tsx`): three rows of eleven columns, in the
// program's own colour. Every program of the registry of the subscriptions has one (ADR-3383): the table's type asks for
// it, so a further entry of the registry does not build without its logo.
import type { ReactNode } from 'react';
import { type Subscription, SUBSCRIPTIONS } from '../../../core/subscriptions/kinds';
import { CLAUDE } from '../../task-tabs/terminal/theme';

export interface Logo {
  readonly color: string;
  /** Beside the name, the model and the working directory. */
  readonly rows: readonly [ReactNode, ReactNode, ReactNode];
}

/** The black of the first logo's eyes. */
const eyes = (text: string) => <span style={{ background: '#000000' }}>{text}</span>;

const LOGOS: Readonly<Record<Subscription['program'], Logo>> = {
  'claude-code': {
    color: CLAUDE.claude,
    rows: [
      <>
        {' ▐'}
        {eyes('▛███▛█')}
      </>,
      <>
        {'▝▜'}
        {eyes('█████')}
        {'█▀'}
      </>,
      ' ▝▝   ▝▝ ',
    ],
  },
  // the prompt sign of its own command line, in a box
  'codex-app-server': { color: CLAUDE.text, rows: [' ╭──────╮', ' │ >_   │', ' ╰──────╯'] },
};

/** The logo of the program `code`; null for one the registry does not name. */
export function logoOf(code: string): Logo | null {
  const known = SUBSCRIPTIONS.find((entry) => entry.program === code);
  return known === undefined ? null : LOGOS[known.program];
}

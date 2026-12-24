// The hub switch `admin_private_accesses` (ADR-1907) for the tests of the note on a release (`AdminPrivateNote`): the
// hub configuration in the store with the switch on, off, or - an older hub - without it, and the note's text in each
// locale from the catalog the app reads.
import { act } from '@testing-library/react';
import de from '../../src/core/i18n/lazy/subscription-login.de.json';
import en from '../../src/core/i18n/lazy/subscription-login.en.json';
import { ADMIN_PRIVATE_ACCESSES } from '../../src/core/work/features';
import type { CredWorld } from '../core/credentials/world';

/** The note's text per locale, as the catalog of `subscription-login` holds it. */
export const adminPrivateTexts: readonly (readonly ['en' | 'de', string])[] = [
  ['en', en['orgs.admin-private']],
  ['de', de['orgs.admin-private']],
];

/** The hub configuration names the switch on (`true`), off (`false`), or not at all (`undefined`, an older hub). */
export function configured(t: CredWorld, on: boolean | undefined) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: on === undefined ? {} : { [ADMIN_PRIVATE_ACCESSES]: on } } as never,
    })),
  );
}

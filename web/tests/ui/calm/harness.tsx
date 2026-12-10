// Shared set-up of the tests of the calm building blocks (ADR-796): a block in the i18n of a locale and a memory
// router whose address the test reads (`address()`), as the blocks keep their state in the query and the fragment.
import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';

function Address() {
  const location = useLocation();
  return (
    <output hidden data-testid="harness.address">{`${location.pathname}${location.search}${location.hash}`}</output>
  );
}

/** The address of the router (path, query and fragment). */
export const address = (): string => screen.getByTestId('harness.address').textContent;

function Frame({
  locale,
  at,
  children,
}: {
  readonly locale: Locale;
  readonly at: string;
  readonly children: ReactNode;
}) {
  return (
    <I18nProvider value={createI18n(locale)}>
      <MemoryRouter initialEntries={[at]}>
        <Address />
        {children}
      </MemoryRouter>
    </I18nProvider>
  );
}

/** Renders `node` in `locale` at the address `at`; `update` renders another node in the same router. */
export function mount(node: ReactNode, locale: Locale = 'en', at = '/page') {
  const view = render(
    <Frame locale={locale} at={at}>
      {node}
    </Frame>,
  );
  return {
    ...view,
    update: (next: ReactNode) =>
      view.rerender(
        <Frame locale={locale} at={at}>
          {next}
        </Frame>,
      ),
  };
}

// U-WEB-ui-members (screens): the access of a new member per workgroup in the shared picker – every workgroup beyond ten
// is found by its name, and each chosen one stays named with its access.
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import type { Access } from '../../src/core/org/members';
import type { Directory } from '../../src/core/tasks/directory';
import { I18nProvider } from '../../src/ui/i18n';
import { AccessPicker } from '../../src/ui/screens/members/AccessPicker';

const seen = vi.fn();

function Form({ count }: { readonly count: number }) {
  const [value, setValue] = useState<Record<string, Access>>({});
  const wgs = Array.from({ length: count }, (_, index) => `wg${index}`);
  // the last workgroup has no known name
  const workgroups = new Map(wgs.slice(0, -1).map((wg, index) => [wg, `Team ${index}`]));
  return (
    <AccessPicker
      wgs={wgs}
      directory={{ workgroups } as unknown as Directory}
      value={value}
      onChange={(next) => {
        seen(next);
        setValue(next);
      }}
      testId="access"
    />
  );
}

const mount = (count: number) =>
  render(
    <I18nProvider value={createI18n('en')}>
      <Form count={count} />
    </I18nProvider>,
  );
const choose = (wg: string, value: string) =>
  fireEvent.change(screen.getByTestId(`access.${wg}`), { target: { value } });
const search = (value: string) => fireEvent.change(screen.getByTestId('access.search'), { target: { value } });

describe('AccessPicker', () => {
  it('shows a few workgroups alone, and nothing without one', () => {
    const few = mount(3);
    expect(screen.getByLabelText('Team 0')).toHaveValue('');
    expect(screen.getByLabelText('Workgroup')).toBe(screen.getByTestId('access.wg2'));
    expect(screen.queryByTestId('access.search')).toBeNull();
    few.unmount();
    expect(mount(0).container).toBeEmptyDOMElement();
  });

  it('finds a workgroup by its name and names every chosen one with its access', () => {
    mount(15);
    expect(screen.getAllByRole('combobox')).toHaveLength(10);
    expect(screen.getByTestId('access.search')).toHaveAccessibleName('Search workgroups');
    expect(screen.queryByTestId('access.chosen')).toBeNull();
    choose('wg1', 'read');
    search('team 13');
    choose('wg13', 'write');
    expect(seen).toHaveBeenLastCalledWith({ wg1: 'read', wg13: 'write' });
    expect(screen.queryByTestId('access.wg1')).toBeNull();
    expect(screen.getByTestId('access.chosen')).toHaveTextContent('Chosen (2): Team 1 (Read), Team 13 (Write)');
    choose('wg13', '');
    expect(seen).toHaveBeenLastCalledWith({ wg1: 'read' });
    expect(screen.getByTestId('access.chosen')).toHaveTextContent('Chosen (1): Team 1 (Read)');
  });
});

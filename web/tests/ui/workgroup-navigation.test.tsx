// The ways between the workgroups and their pages: the tab bar of one workgroup (`WorkgroupTabs`), whose current page
// alone is marked and whose links lead to the workgroup's own pages, and the order of the workgroups in the sidebar
// (`sidebarOrder`) where names are missing or the same.
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { I18nProvider } from '../../src/ui/i18n';
import { sidebarOrder } from '../../src/ui/responsive/Workgroups';
import { WORKGROUP_TABS, WorkgroupTabs } from '../../src/ui/screens/workgroups/WorkgroupTabs';

describe('the tab bar of a workgroup', () => {
  it.each(WORKGROUP_TABS)('marks only the page "%s" and leads to every page of the workgroup', (current) => {
    render(
      <I18nProvider value={createI18n('en')}>
        <MemoryRouter>
          <WorkgroupTabs org="org" wg="team" current={current} />
        </MemoryRouter>
      </I18nProvider>,
    );
    const links = screen.getAllByRole('link');
    expect(links.map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['Tasks', '/o/org/w/team'],
      ['All tasks', '/o/org/w/team/all'],
      ['Pull requests', '/o/org/w/team/pulls'],
      ['Whiteboard', '/o/org/w/team/whiteboard'],
      ['Settings', '/o/org/w/team/settings'],
    ]);
    expect(links.filter((link) => link.getAttribute('aria-current') === 'page')).toEqual([
      screen.getByTestId(`workgroup.tabs.${current}`),
    ]);
  });
});

describe('the order of the workgroups in the sidebar', () => {
  const row = (id: string, name: string | null) => ({
    id,
    name,
    isDefault: false,
    archived: false,
    myAccess: 'write' as const,
    devices: [],
  });
  const order = (rows: ReturnType<typeof row>[]) => sidebarOrder(rows, 'en').map((item) => item.id);

  it('puts workgroups of the same name, and those without a read name after them, in the order of their IDs', () => {
    const rows = [row('d', null), row('b', 'Team'), row('c', null), row('a', 'team')];
    expect(order(rows)).toEqual(['a', 'b', 'c', 'd']);
    expect(order([...rows].reverse())).toEqual(['a', 'b', 'c', 'd']);
  });
});

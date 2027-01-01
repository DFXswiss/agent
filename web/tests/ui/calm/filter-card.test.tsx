// The filter card behind the magnifier in the head of a page (06-web.md section 12.3a, "Filter card"): closed it renders
// nothing, the button opens and closes it by pointer and keyboard, Escape closes it, the focus goes to the search field
// and back, and a filter set while it is closed shows as a mark and in the name of the button.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { cleanup, fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import type { Locale } from '../../../src/core/i18n';
import { FilterPanel, FilterToggle, useFilterCard } from '../../../src/ui/calm/FilterCard';
import { Info } from '../../../src/ui/calm/Info';
import { PageHead } from '../../../src/ui/calm/Page';
import { PICKER_LIMIT } from '../../../src/ui/lists/Picker';
import { PickerSelect } from '../../../src/ui/lists/PickerSelect';
import { mount } from './harness';

/** A page with a filter card whose one filter is the text of its search. */
function Probe({ text, choices = 2 }: { readonly text: string; readonly choices?: number }) {
  const [value, setValue] = useState(text);
  const card = useFilterCard(value === '' ? 0 : 1);
  const { field } = card;
  return (
    <main>
      <PageHead
        title="Page"
        filter={<FilterToggle card={card} testId="probe" />}
        tools={<button type="button">Add</button>}
        testId="head"
      />
      <FilterPanel card={card} testId="probe">
        <input
          ref={field}
          type="search"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          data-testid="field"
        />
        <PickerSelect
          id="choice"
          className=""
          options={Array.from({ length: choices }, (_, index) => ({ value: `${index}`, label: `Choice ${index}` }))}
          value="0"
          onChange={() => undefined}
          testId="choice"
        />
      </FilterPanel>
    </main>
  );
}

const show = (text = '', locale?: Locale) => mount(<Probe text={text} />, locale);
const toggle = () => screen.getByTestId('probe.toggle');
const panel = () => screen.getByTestId('probe.panel');

describe('the filter card', () => {
  it('is closed and empty at first, behind a named button of 44 px that controls it', () => {
    show();
    expect(panel()).toHaveAttribute('hidden');
    expect(panel()).toBeEmptyDOMElement();
    expect(screen.getByRole('button', { name: 'Search and filters' })).toBe(toggle());
    expect(toggle()).toHaveAttribute('type', 'button');
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(toggle()).toHaveAttribute('aria-controls', panel().id);
    expect(toggle()).toHaveAttribute('title', 'Search and filters');
    // the touch target; the negative margin keeps the line of the heading (32 px) as high as it is without the button
    expect(toggle()).toHaveClass('h-11', 'w-11', '-my-2', 'focus-visible:outline');
    expect(screen.queryByTestId('probe.mark')).toBeNull();
    // on the line of the heading, before the tools and not among them, so it stays there where the tools wrap
    expect(screen.getByTestId('head.title').nextElementSibling).toBe(toggle());
    expect(toggle().parentElement!.nextElementSibling).toBe(screen.getByTestId('head.tools'));
  });

  it('marks its head for the stylesheet, without a negative side margin, and leaves another head as it is', () => {
    // jsdom has no layout: the widths are measured by e2e/volume/milestones.spec.ts, this pins what they rest on
    show();
    const head = screen.getByTestId('head');
    expect(head).toHaveClass('filter-head');
    expect(screen.getByTestId('head.tools')).toHaveClass('filter-head-tools', 'max-w-full');
    expect(toggle().parentElement).toHaveClass('max-w-full', 'grow');
    for (const node of [head, ...head.querySelectorAll('*')])
      expect(node.getAttribute('class') ?? '').not.toMatch(/(^|[\s:])-m[xlr]?-/);
    const styles = readFileSync(join(import.meta.dirname, '../../../src/index.css'), 'utf8');
    expect(styles).toContain('.filter-head > .filter-head-tools {');
    expect(styles).toContain('.filter-head-tools > :last-child {');
    cleanup();
    mount(<PageHead title="Page" tools={<button type="button">Add</button>} testId="head" />);
    expect(screen.getByTestId('head.title').parentElement).toBe(screen.getByTestId('head'));
    expect(screen.getByTestId('head.title').nextElementSibling).toBe(screen.getByTestId('head.tools'));
    expect(screen.getByTestId('head').className).toBe('flex min-w-0 flex-wrap items-center gap-4 md:-mb-2');
    expect(screen.getByTestId('head.tools')).not.toHaveClass('filter-head-tools');
  });

  it("marks the place of the heading's (i), whose whole target stays clear of the button, only beside a button", () => {
    const info = (
      <Info topic="Page" testId="info">
        Text
      </Info>
    );
    const lead = () => screen.getByTestId('info').parentElement!;
    mount(<PageHead title="Page" info={info} filter={<button type="button" data-testid="filter" />} testId="head" />);
    // a direct child of the marked place, 44 px wide and high: what the rule of the stylesheet takes hold of
    expect(lead()).toHaveClass('filter-head-lead');
    expect(lead().nextElementSibling).toBe(screen.getByTestId('filter'));
    expect(screen.getByTestId('info').tagName).toBe('BUTTON');
    expect(screen.getByTestId('info')).toHaveClass('h-11', 'w-11', 'shrink-0', '-mr-3');
    // its 12 px beside the line go to the heading there, and no longer towards the button
    const styles = readFileSync(join(import.meta.dirname, '../../../src/index.css'), 'utf8');
    expect(styles).toMatch(/\.filter-head \.filter-head-lead > button \{\s+margin-left: -12px;\s+margin-right: 0;/);
    cleanup();
    mount(<PageHead title="Page" info={info} testId="head" />);
    expect(lead().className).toBe('mr-auto flex min-w-0 items-center gap-x-1');
  });

  it('opens and closes a card whose search field does not take the focus, which stays on the button', () => {
    function Bare() {
      const card = useFilterCard(0);
      return (
        <>
          <FilterToggle card={card} testId="probe" />
          <FilterPanel card={card} testId="probe">
            <input data-testid="field" />
          </FilterPanel>
        </>
      );
    }
    mount(<Bare />);
    toggle().focus();
    fireEvent.click(toggle());
    expect(screen.getByTestId('field')).toBeVisible();
    expect(toggle()).toHaveFocus();
    fireEvent.click(toggle());
    expect(panel()).toBeEmptyDOMElement();
    expect(toggle()).toHaveFocus();
  });

  it('opens with a click and gives the search the focus; a second click closes it and takes the focus back', () => {
    show();
    fireEvent.click(toggle());
    expect(panel()).not.toHaveAttribute('hidden');
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('field')).toHaveFocus();
    fireEvent.click(toggle());
    expect(panel()).toBeEmptyDOMElement();
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(toggle()).toHaveFocus();
  });

  it.each(['{Enter}', ' '])('opens and closes with the key "%s" on the button', async (key) => {
    const user = userEvent.setup();
    show();
    await user.tab();
    expect(toggle()).toHaveFocus();
    await user.keyboard(key);
    expect(screen.getByTestId('field')).toHaveFocus();
    toggle().focus();
    await user.keyboard(key);
    expect(screen.queryByTestId('field')).toBeNull();
    expect(toggle()).toHaveFocus();
  });

  it('closes with Escape from the field and from the button, and keeps the text of the search', () => {
    show();
    fireEvent.click(toggle());
    const field = screen.getByTestId('field');
    fireEvent.change(field, { target: { value: 'pay' } });
    // another key does nothing; the default of Escape, which clears a search field, is taken
    expect(fireEvent.keyDown(field, { key: 'a' })).toBe(true);
    expect(fireEvent.keyDown(field, { key: 'Escape' })).toBe(false);
    expect(panel()).toBeEmptyDOMElement();
    expect(toggle()).toHaveFocus();
    // closed there is nothing to close
    expect(fireEvent.keyDown(toggle(), { key: 'Escape' })).toBe(true);
    fireEvent.click(toggle());
    expect(screen.getByTestId('field')).toHaveValue('pay');
    toggle().focus();
    fireEvent.keyDown(toggle(), { key: 'Escape' });
    expect(panel()).toBeEmptyDOMElement();
    expect(toggle()).toHaveFocus();
  });

  it('closes with Escape from a select, whose open choices take their own Escape first', () => {
    // a native select: the browser keeps the Escape that closes its list, the page gets only the one on the closed field
    show();
    fireEvent.click(toggle());
    expect(screen.getByTestId('choice').tagName).toBe('SELECT');
    fireEvent.keyDown(screen.getByTestId('choice'), { key: 'Escape' });
    expect(panel()).toBeEmptyDOMElement();
    expect(toggle()).toHaveFocus();
    cleanup();
    // the searched one of a long list closes its choices, then the card
    mount(<Probe text="" choices={PICKER_LIMIT + 1} />);
    fireEvent.click(toggle());
    const choice = screen.getByTestId('choice');
    fireEvent.click(choice);
    expect(choice).toHaveAttribute('aria-expanded', 'true');
    fireEvent.keyDown(choice, { key: 'Escape' });
    expect(choice).toHaveAttribute('aria-expanded', 'false');
    expect(panel()).not.toHaveAttribute('hidden');
    fireEvent.keyDown(choice, { key: 'Escape' });
    expect(panel()).toBeEmptyDOMElement();
    expect(toggle()).toHaveFocus();
  });

  it('is open when the page opens with a filter, without taking the focus, and marks the filter once closed', () => {
    show('pay');
    expect(screen.getByTestId('field')).toHaveValue('pay');
    expect(document.body).toHaveFocus();
    // the open card shows its filters itself
    expect(screen.queryByTestId('probe.mark')).toBeNull();
    expect(toggle()).toHaveAccessibleName('Search and filters');
    fireEvent.click(toggle());
    expect(screen.getByTestId('probe.mark')).toHaveTextContent('1');
    expect(toggle()).toHaveAccessibleName('Search and filters (1 active)');
  });

  it('speaks German', () => {
    show('pay', 'de');
    expect(toggle()).toHaveAccessibleName('Suche und Filter');
    fireEvent.click(toggle());
    expect(toggle()).toHaveAccessibleName('Suche und Filter (1 aktiv)');
  });
});

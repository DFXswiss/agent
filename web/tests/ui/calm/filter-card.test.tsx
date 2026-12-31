// The filter card behind the magnifier in the head of a page (06-web.md section 12.3a, "Filter card"): closed it renders
// nothing, the button opens and closes it by pointer and keyboard, Escape closes it, the focus goes to the search field
// and back, and a filter set while it is closed shows as a mark and in the name of the button.
import { cleanup, fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import type { Locale } from '../../../src/core/i18n';
import { FilterPanel, FilterToggle, useFilterCard } from '../../../src/ui/calm/FilterCard';
import { HEAD_LAST_TOOL, PageHead } from '../../../src/ui/calm/Page';
import { mount } from './harness';

/** A page with a filter card whose one filter is the text of its search. */
function Probe({ text }: { readonly text: string }) {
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

  it('takes its 44 px below md from empty space, and leaves a head without it as it is', () => {
    // jsdom has no layout: the widths are measured by e2e/volume/milestones.spec.ts, this pins what they rest on
    show();
    expect(toggle().parentElement).toHaveClass('max-md:-mr-4', 'max-w-full', 'grow');
    expect(screen.getByTestId('head.tools')).toHaveClass('max-md:-mr-7', 'max-w-full');
    // 16 px of the gap, and 28 px at the end of the last tool: 24 px behind it and 4 px of its padding
    expect(HEAD_LAST_TOOL.split(' ')).toEqual(['max-md:mr-6', 'max-md:px-1']);
    cleanup();
    mount(<PageHead title="Page" tools={<button type="button">Add</button>} testId="head" />);
    expect(screen.getByTestId('head.title').parentElement).toBe(screen.getByTestId('head'));
    expect(screen.getByTestId('head.title').nextElementSibling).toBe(screen.getByTestId('head.tools'));
    expect(screen.getByTestId('head.tools')).not.toHaveClass('max-md:-mr-7');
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

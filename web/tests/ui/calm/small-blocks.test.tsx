// U-WEB-calm-blocks (ADR-796): the small building blocks of calm pages – a state in words, a share as a bar, a name
// with its ID on demand, a time and a folded detail – in German and English, by keyboard, with their test ids.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { type ReactNode, useEffect, useState } from 'react';
import { createMemoryRouter, RouterProvider, useNavigate } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Disclosure, DisclosureTrigger } from '../../../src/ui/calm/Disclosure';
import { COPIED_MS, NameWithId } from '../../../src/ui/calm/NameWithId';
import { StateLabel } from '../../../src/ui/calm/StateLabel';
import { CLOCK_MS, TimeLabel } from '../../../src/ui/calm/TimeLabel';
import { TimeSentence } from '../../../src/ui/calm/TimeSentence';
import { UsageBar } from '../../../src/ui/calm/UsageBar';
import { useQueryParam, useUrlFilters, type WriteMode } from '../../../src/ui/calm/useQuery';
import { PROVIDER_FUTURE, ROUTER_FUTURE } from '../../../src/ui/router';
import { address, mount } from './harness';

const ZURICH = 'Europe/Zurich';
/** 2026-12-08 14:00 in Zurich. */
const NOW = Date.UTC(2026, 11, 8, 13, 0, 0);
const MINUTE = 60_000;

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('StateLabel', () => {
  it('shows the word in the tone and keeps the code out of the text', () => {
    mount(<StateLabel label="Läuft" tone="busy" code="running" />, 'de');
    const badge = screen.getByTestId('calm.state');
    expect(badge).toHaveTextContent(/^Läuft$/);
    expect(badge).toHaveAttribute('data-tone', 'busy');
    expect(badge).toHaveAttribute('data-state', 'running');
    expect(badge.className).toContain('text-sm font-medium text-gray-900');
    // the design's ring in front of the word, never a dot
    expect(badge.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
    expect(badge.querySelector('svg')).toHaveAttribute('data-ring', 'work');
    expect(badge.querySelector('.rounded-full')).toBeNull();
  });

  it('is neutral by default, without a code, under its own test id', () => {
    mount(<StateLabel label="Paused" testId="subs.state" />);
    const badge = screen.getByTestId('subs.state');
    expect(badge).toHaveAttribute('data-tone', 'neutral');
    expect(badge).not.toHaveAttribute('data-state');
    expect(badge.querySelector('svg')).toHaveAttribute('data-ring', 'idle');
  });

  it.each([
    ['good', 'ok', '#16a34a'],
    ['warn', 'wait', '#eab308'],
    ['bad', 'bad', '#dc2626'],
  ] as const)('has the ring of the tone %s', (tone, ring, colour) => {
    mount(<StateLabel label="State" tone={tone} />);
    const mark = screen.getByTestId('calm.state').querySelector('svg')!;
    expect(mark).toHaveAttribute('data-ring', ring);
    expect(mark.innerHTML).toContain(colour);
  });

  it.each([
    ['idle', 'stroke-dasharray', '2.4 2.3'],
    ['wait', 'stroke-dasharray', '18.85 37.70'],
    ['work', 'stroke-dasharray', '9.42 37.70'],
    ['cancel', 'd', 'M4 12L12 4'],
    ['ok', 'd', 'M5.6 8.1l1.7 1.7 3.1-3.3'],
    ['bad', 'd', 'M5.5 5.5l5 5M10.5 5.5l-5 5'],
  ] as const)('draws the %s ring a caller names over the tone', (ring, attribute, value) => {
    mount(<StateLabel label="State" tone="good" ring={ring} data={{ 'data-run': 'r1' }} />);
    const badge = screen.getByTestId('calm.state');
    expect(badge).toHaveAttribute('data-run', 'r1');
    expect(badge.querySelector('svg')).toHaveAttribute('data-ring', ring);
    expect(badge.querySelector(`[${attribute}="${value}"]`)).not.toBeNull();
  });

  it('draws "done" as the disc of the theme with its check', () => {
    mount(<StateLabel label="Stopped" ring="done" />);
    const mark = screen.getByTestId('calm.state').querySelector('svg')!;
    expect(mark.querySelector('circle')).toHaveClass('fill-theme-mark-closed');
    expect(mark.querySelector('path')).toHaveClass('stroke-theme-mark-closed-check');
  });

  it("passes the caller's data attributes to a lozenge as well", () => {
    mount(<StateLabel label="Done" fill="completed" data={{ 'data-run': 'r2' }} />);
    expect(screen.getByTestId('calm.state')).toHaveAttribute('data-run', 'r2');
  });

  it('stays on one line by default and wraps a long label with a live status on request', () => {
    const view = mount(<StateLabel label="Running" />);
    expect(screen.getByTestId('calm.state')).toHaveClass('whitespace-nowrap');
    expect(screen.getByTestId('calm.state')).not.toHaveAttribute('role');
    view.unmount();
    mount(<StateLabel label="Tight: little reserve, memory pressure" tone="warn" wrap role="status" />);
    const badge = screen.getByRole('status');
    expect(badge).toHaveTextContent('Tight: little reserve, memory pressure');
    expect(badge).not.toHaveClass('whitespace-nowrap');
    expect(badge).toHaveClass('min-w-0');
  });

  it('keeps a word on one line, and lets a sentence wrap within its line', () => {
    mount(<StateLabel label="Open" testId="word" />);
    expect(screen.getByTestId('word').className).toContain('whitespace-nowrap');
    mount(<StateLabel label="The state could not be read: the hub does not keep this repository yet." wrap />);
    const sentence = screen.getByTestId('calm.state');
    expect(sentence.className).not.toContain('whitespace-nowrap');
    expect(sentence.className).toContain('min-w-0 max-w-full');
    expect(sentence).toHaveTextContent(/^The state could not be read: the hub does not keep this repository yet\.$/);
    expect(sentence.querySelector(':scope > span:not([aria-hidden])')!.className).toContain('[overflow-wrap:anywhere]');
  });
});

describe('UsageBar', () => {
  it('is a named meter with the percentage of the German locale', () => {
    mount(<UsageBar share={0.235} label="Vom Wochenlimit verbraucht" />, 'de');
    const meter = screen.getByRole('meter', { name: 'Vom Wochenlimit verbraucht' });
    expect(meter).toHaveAttribute('aria-valuenow', '24');
    expect(meter).toHaveAttribute('aria-valuemin', '0');
    expect(meter).toHaveAttribute('aria-valuemax', '100');
    expect(meter).toHaveAttribute('aria-valuetext', '23,5 %');
    expect(meter.firstElementChild).toHaveStyle({ width: '24%' });
    expect(meter.firstElementChild!.className).toContain('bg-blue-700');
    expect(screen.getByTestId('calm.usage.value')).toHaveTextContent('23,5 %');
    expect(screen.getByTestId('calm.usage.value')).toHaveAttribute('aria-hidden', 'true');
  });

  it('formats by the English locale, takes a tone and can leave the number away', () => {
    mount(<UsageBar share={0.9} label="Used" tone="bad" number={false} testId="subs.usage" />);
    const meter = screen.getByTestId('subs.usage.bar');
    expect(meter).toHaveAttribute('aria-valuetext', '90%');
    expect(meter.firstElementChild!.className).toContain('bg-red-600');
    expect(screen.getByTestId('subs.usage')).toHaveAttribute('data-tone', 'bad');
    expect(screen.queryByTestId('subs.usage.value')).toBeNull();
  });

  it.each([
    [1.7, '100', '100%'],
    [-0.2, '0', '0%'],
    [Number.NaN, '0', '0%'],
  ])('shows the share %s as the nearest end', (share, now, text) => {
    mount(<UsageBar share={share} label="Used" />);
    const meter = screen.getByRole('meter');
    expect(meter).toHaveAttribute('aria-valuenow', now);
    expect(screen.getByTestId('calm.usage.value')).toHaveTextContent(text);
  });
});

describe('NameWithId', () => {
  const ID = '0193002d-0000-7000-8000-000000000042';

  it('shows the name, never the ID, and copies the ID with a confirmation that goes again', async () => {
    vi.useFakeTimers();
    const copy = vi.fn(() => Promise.resolve());
    mount(<NameWithId name="Büro Zürich" id={ID} copy={copy} />, 'de');
    expect(screen.getByTestId('calm.name')).toHaveTextContent(/^Büro Zürich$/);
    expect(document.body.textContent).not.toContain(ID);
    const button = screen.getByRole('button', { name: 'ID von Büro Zürich kopieren' });
    expect(button).toHaveAttribute('title', 'ID kopieren');
    expect(button).toHaveAttribute('data-copy', 'idle');
    const status = screen.getByRole('status');
    expect(status).toBeEmptyDOMElement();
    fireEvent.click(button);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(copy).toHaveBeenCalledWith(ID);
    expect(status).toHaveTextContent('ID kopiert');
    expect(status.className).toContain('text-green-800');
    expect(button).toHaveAttribute('data-copy', 'copied');
    await act(() => vi.advanceTimersByTimeAsync(COPIED_MS));
    expect(status).toBeEmptyDOMElement();
    expect(button).toHaveAttribute('data-copy', 'idle');
  });

  it('says in English that the ID could not be copied', async () => {
    const copy = vi.fn(() => Promise.reject(new Error('denied')));
    mount(
      <NameWithId name="Office" id={ID} copy={copy} testId="devices.name">
        <a href="/device">Office (link)</a>
      </NameWithId>,
    );
    expect(screen.getByTestId('devices.name.text')).toHaveTextContent('Office (link)');
    fireEvent.click(screen.getByRole('button', { name: 'Copy the ID of Office' }));
    expect(await screen.findByText('The ID could not be copied.')).toBe(screen.getByTestId('calm.copy-id.status'));
    expect(screen.getByTestId('calm.copy-id.status').className).toContain('text-red-800');
    expect(screen.getByTestId('calm.copy-id')).toHaveAttribute('data-copy', 'failed');
  });

  it('writes to the clipboard of the browser by default and by keyboard', async () => {
    // user-event gives jsdom a clipboard
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText');
    mount(<NameWithId name="Office" id={ID} />);
    await user.tab();
    expect(screen.getByTestId('calm.copy-id')).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(await screen.findByText('ID copied')).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith(ID);
  });

  it('fails calmly in a browser without a clipboard', async () => {
    vi.stubGlobal('navigator', { clipboard: undefined });
    mount(<NameWithId name="Office" id={ID} />);
    fireEvent.click(screen.getByTestId('calm.copy-id'));
    expect(await screen.findByText('The ID could not be copied.')).toBeInTheDocument();
  });

  it('stops the timer of a confirmation when it goes with the page', async () => {
    vi.useFakeTimers();
    const view = mount(<NameWithId name="Office" id={ID} copy={() => Promise.resolve()} />);
    fireEvent.click(screen.getByTestId('calm.copy-id'));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(vi.getTimerCount()).toBe(1);
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('TimeLabel', () => {
  it('shows a relative label and the exact time on demand, by keyboard, in German', async () => {
    const user = userEvent.setup();
    mount(<TimeLabel at={NOW - 5 * MINUTE} now={NOW} timeZone={ZURICH} />, 'de');
    const block = screen.getByTestId('calm.time');
    expect(block).toHaveAttribute('data-variant', 'relative');
    const toggle = screen.getByRole('button', { name: 'vor 5 Min. – genaue Zeit anzeigen' });
    expect(toggle).toHaveTextContent(/^vor 5 Min\.$/);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle.querySelector('time')).toHaveAttribute('datetime', '2026-12-08T12:55:00.000Z');
    const exact = screen.getByTestId('calm.time.exact');
    expect(toggle).toHaveAttribute('aria-controls', exact.id);
    expect(exact).not.toBeVisible();
    expect(exact).toBeEmptyDOMElement();
    await user.tab();
    expect(toggle).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(exact).toBeVisible();
    expect(exact).toHaveTextContent('08.12.2026, 13:55');
    await user.keyboard(' ');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(exact).toBeEmptyDOMElement();
  });

  it('shows the same in English and opens by a tap', () => {
    mount(<TimeLabel at={NOW - 26 * 60 * MINUTE} now={NOW} timeZone={ZURICH} testId="subs.seen" />);
    const toggle = screen.getByTestId('subs.seen.toggle');
    expect(toggle).toHaveAccessibleName('yesterday – show the exact time');
    fireEvent.click(toggle);
    expect(screen.getByTestId('subs.seen.exact')).toHaveTextContent('12/07/2026, 12:00');
  });

  it('counts down to a reset and says "now" once it is reached', () => {
    const at = NOW + 134 * MINUTE;
    const view = mount(<TimeLabel variant="until" at={at} now={NOW} timeZone={ZURICH} />, 'de');
    expect(screen.getByTestId('calm.time')).toHaveAttribute('data-variant', 'until');
    expect(screen.getByTestId('calm.time.toggle')).toHaveTextContent(/^in 2 Std\. 14 Min\.$/);
    fireEvent.click(screen.getByTestId('calm.time.toggle'));
    expect(screen.getByTestId('calm.time.exact')).toHaveTextContent('08.12.2026, 16:14');
    view.update(<TimeLabel variant="until" at={at} now={at} timeZone={ZURICH} />);
    expect(screen.getByTestId('calm.time.toggle')).toHaveTextContent(/^jetzt$/);
  });

  it('counts down in English', () => {
    mount(<TimeLabel variant="until" at={NOW + 5 * MINUTE} now={NOW} timeZone={ZURICH} />);
    expect(screen.getByTestId('calm.time.toggle')).toHaveTextContent(/^in 5 min$/);
  });

  it('shows a log time and an exact time as plain text, never milliseconds', () => {
    const at = Date.UTC(2026, 11, 7, 9, 7, 3, 987);
    mount(
      <>
        <TimeLabel variant="log" at={at} now={NOW} timeZone={ZURICH} testId="log.time" />
        <TimeLabel variant="log" at={at + 24 * 60 * MINUTE} now={NOW} timeZone={ZURICH} testId="log.today" />
        <TimeLabel variant="exact" at={at} now={NOW} timeZone={ZURICH} testId="log.exact" />
      </>,
      'de',
    );
    expect(screen.getByTestId('log.time')).toHaveTextContent(/^07\.12\.2026 10:07:03$/);
    expect(screen.getByTestId('log.time').tagName).toBe('TIME');
    expect(screen.getByTestId('log.time')).toHaveAttribute('datetime', '2026-12-07T09:07:03.987Z');
    expect(screen.getByTestId('log.time')).toHaveAttribute('data-variant', 'log');
    expect(screen.getByTestId('log.today')).toHaveTextContent(/^10:07:03$/);
    expect(screen.getByTestId('log.exact')).toHaveTextContent(/^07\.12\.2026, 10:07$/);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('is plain text inside another control', () => {
    mount(<TimeLabel at={NOW - 3 * 60 * MINUTE} now={NOW} timeZone={ZURICH} plain />);
    expect(screen.getByTestId('calm.time')).toHaveTextContent(/^3 h ago$/);
    expect(screen.getByTestId('calm.time').tagName).toBe('TIME');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('reads the browser time and zone by itself and follows the clock', () => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
    mount(<TimeLabel at={NOW - 5 * MINUTE} />);
    expect(screen.getByTestId('calm.time.toggle')).toHaveTextContent('5 min ago');
    act(() => void vi.advanceTimersByTime(CLOCK_MS * 2));
    expect(screen.getByTestId('calm.time.toggle')).toHaveTextContent('6 min ago');
  });
});

describe('TimeSentence', () => {
  it('puts the time where the sentence names it, and stays text alone where it names none', () => {
    const view = mount(
      <p data-testid="sentence">
        <TimeSentence at={NOW - 5 * MINUTE} now={NOW} timeZone={ZURICH} text={(time) => `Seen ${time} by the hub`} />
      </p>,
    );
    expect(screen.getByTestId('sentence')).toHaveTextContent('Seen 5 min ago by the hub');
    expect(screen.getByTestId('calm.time.toggle')).toHaveTextContent('5 min ago');
    view.update(
      <p data-testid="sentence">
        <TimeSentence at={NOW - 5 * MINUTE} now={NOW} timeZone={ZURICH} text={() => 'Never seen'} />
      </p>,
    );
    expect(screen.getByTestId('sentence')).toHaveTextContent(/^Never seen$/);
    expect(screen.queryByTestId('calm.time.toggle')).toBeNull();
  });
});

describe('Disclosure', () => {
  it('is closed by default and opens by keyboard, building its content only then', async () => {
    const user = userEvent.setup();
    const built = vi.fn();
    function Detail() {
      built();
      return <p>Detail text</p>;
    }
    mount(
      <Disclosure summary="Verlauf" hint="3 Einträge">
        <Detail />
      </Disclosure>,
      'de',
    );
    const toggle = screen.getByTestId('calm.disclosure.toggle');
    const panel = screen.getByTestId('calm.disclosure.panel');
    expect(toggle).toHaveTextContent('Verlauf3 Einträge');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveAttribute('aria-controls', panel.id);
    expect(panel).not.toBeVisible();
    expect(built).not.toHaveBeenCalled();
    expect(screen.getByTestId('calm.disclosure')).toHaveAttribute('data-open', 'false');
    expect(toggle.querySelector('svg')!.getAttribute('class')).not.toContain('rotate-90');
    await user.tab();
    await user.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(panel).toBeVisible();
    expect(panel).toHaveTextContent('Detail text');
    expect(toggle.querySelector('svg')!.getAttribute('class')).toContain('rotate-90');
    expect(address()).toBe('/page');
    await user.keyboard('{Enter}');
    expect(panel).not.toBeVisible();
    expect(panel).toBeEmptyDOMElement();
  });

  it('can start open, without a hint, under its own test id', () => {
    mount(
      <Disclosure summary="History" defaultOpen testId="subs.history">
        <p>Detail text</p>
      </Disclosure>,
    );
    expect(screen.getByTestId('subs.history.toggle')).toHaveTextContent(/^History$/);
    expect(screen.getByTestId('subs.history.panel')).toBeVisible();
    fireEvent.click(screen.getByTestId('subs.history.toggle'));
    expect(screen.getByTestId('subs.history.panel')).not.toBeVisible();
  });

  it('lays out nothing itself when inline: the button is an item of the row, the detail a line below it', () => {
    mount(
      <div className="flex flex-wrap">
        <span>Name</span>
        <Disclosure summary="Details" inline>
          <p>Detail text</p>
        </Disclosure>
        <button type="button">Action</button>
      </div>,
    );
    const block = screen.getByTestId('calm.disclosure');
    const toggle = screen.getByTestId('calm.disclosure.toggle');
    const panel = screen.getByTestId('calm.disclosure.panel');
    expect(block.className).toBe('contents');
    // a button of the row with a full touch target, not a line of its own
    expect(toggle.className).toContain('inline-flex min-h-11 min-w-11');
    expect(toggle.classList).not.toContain('w-full');
    // never wider than the row: a long summary breaks inside it instead of widening the page (ADR-796 C12)
    expect(toggle.classList).toContain('max-w-full');
    expect(toggle.querySelector('span.underline')).toHaveClass('min-w-0', '[overflow-wrap:anywhere]');
    expect(toggle).toHaveAttribute('aria-controls', panel.id);
    expect(panel.className).toContain('order-last');
    expect(panel.className).toContain('basis-full');
    expect(panel).not.toBeVisible();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(panel).toBeVisible();
    expect(panel).toHaveTextContent('Detail text');
  });

  it('keeps its open state in the address and leaves the other keys and the fragment alone', () => {
    mount(
      <Disclosure summary="History" urlKey="history">
        <p>Detail text</p>
      </Disclosure>,
      'en',
      '/page?tab=usage#q=abc',
    );
    const toggle = screen.getByTestId('calm.disclosure.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(address()).toBe('/page?tab=usage&history=1#q=abc');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('calm.disclosure.panel')).toHaveTextContent('Detail text');
    fireEvent.click(toggle);
    expect(address()).toBe('/page?tab=usage#q=abc');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
  });

  it('opens from a deep link', () => {
    mount(
      <Disclosure summary="History" urlKey="history">
        <p>Detail text</p>
      </Disclosure>,
      'en',
      '/page?history=1',
    );
    expect(screen.getByTestId('calm.disclosure.panel')).toBeVisible();
  });

  it('keeps a closed state in the address when it is open by default', () => {
    mount(
      <Disclosure summary="History" urlKey="history" defaultOpen>
        <p>Detail text</p>
      </Disclosure>,
    );
    const toggle = screen.getByTestId('calm.disclosure.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(toggle);
    expect(address()).toBe('/page?history=0');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(address()).toBe('/page');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
  });

  it('offers the toggle alone for a row of a windowed list: controlled by its caller, without a panel', async () => {
    const user = userEvent.setup();
    function Row() {
      const [open, setOpen] = useState(false);
      return (
        <DisclosureTrigger
          open={open}
          onToggle={() => setOpen(!open)}
          summary="Waiting"
          hint="3"
          testId="list.group"
          data={{ 'data-group': 'waiting' }}
        />
      );
    }
    mount(<Row />);
    const toggle = screen.getByTestId('list.group');
    expect(toggle.tagName).toBe('BUTTON');
    expect(toggle).toHaveTextContent(/^Waiting3$/);
    expect(toggle).toHaveAttribute('data-group', 'waiting');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).not.toHaveAttribute('aria-controls');
    expect(toggle.className).toContain('min-h-11');
    // the chevron after the summary and the hint
    expect(toggle.lastElementChild!.tagName.toLowerCase()).toBe('svg');
    await user.tab();
    await user.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle.querySelector('svg')!.getAttribute('class')).toContain('rotate-90');
    expect(document.activeElement).toBe(toggle);
    mount(<DisclosureTrigger open={false} onToggle={() => undefined} summary="Finished" testId="list.bare" />);
    expect(screen.getByTestId('list.bare')).toHaveTextContent(/^Finished$/);
  });

  it('offers the chevron alone for a row whose name stands beside it: named, 44 px, aria-expanded', async () => {
    const user = userEvent.setup();
    function Row() {
      const [open, setOpen] = useState(true);
      return (
        <DisclosureTrigger
          open={open}
          onToggle={() => setOpen(!open)}
          label={open ? 'Hide what it started' : 'Show what it started'}
          testId="list.icon"
          data={{ 'data-row': 'x' }}
        />
      );
    }
    mount(<Row />);
    const toggle = screen.getByTestId('list.icon');
    expect(toggle.tagName).toBe('BUTTON');
    expect(toggle).toHaveTextContent(/^$/);
    expect(toggle).toHaveAttribute('aria-label', 'Hide what it started');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveAttribute('data-row', 'x');
    expect(toggle).not.toHaveAttribute('aria-controls');
    expect(toggle.className).toContain('h-11 w-11');
    expect(toggle.querySelector('svg')!.getAttribute('class')).toContain('rotate-90');
    await user.tab();
    await user.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveAttribute('aria-label', 'Show what it started');
    expect(document.activeElement).toBe(toggle);
  });
});

describe('address hooks', () => {
  const KEYS = ['q', 'state'] as const;

  function Probe() {
    const [sort, setSort] = useQueryParam('sort');
    const filters = useUrlFilters(KEYS);
    return (
      <>
        <output data-testid="probe">{JSON.stringify({ sort, values: filters.values, active: filters.active })}</output>
        <button type="button" data-testid="sort" onClick={() => setSort('name')} />
        <button type="button" data-testid="unsort" onClick={() => setSort(null)} />
        <button type="button" data-testid="state" onClick={() => filters.set('state', 'open')} />
        <button type="button" data-testid="search" onClick={() => filters.set('q', 'büro')} />
        <button type="button" data-testid="reset" onClick={filters.reset} />
      </>
    );
  }
  const probe = () => JSON.parse(screen.getByTestId('probe').textContent!);

  it('read and write single keys, the filters and their reset', () => {
    mount(<Probe />, 'en', '/page?tab=all&state=closed&q=not-the-search');
    expect(probe()).toEqual({ sort: '', values: { q: '', state: 'closed' }, active: ['state'] });
    fireEvent.click(screen.getByTestId('sort'));
    expect(address()).toBe('/page?tab=all&state=closed&q=not-the-search&sort=name');
    fireEvent.click(screen.getByTestId('state'));
    fireEvent.click(screen.getByTestId('search'));
    expect(address()).toBe('/page?tab=all&state=open&q=not-the-search&sort=name#q=b%C3%BCro');
    expect(probe()).toEqual({ sort: 'name', values: { q: 'büro', state: 'open' }, active: ['q', 'state'] });
    fireEvent.click(screen.getByTestId('reset'));
    expect(address()).toBe('/page?tab=all&q=not-the-search&sort=name');
    expect(probe().active).toEqual([]);
    fireEvent.click(screen.getByTestId('unsort'));
    expect(address()).toBe('/page?tab=all&q=not-the-search');
  });

  /** `fromEffect`: the mode of the write its effect makes (`effect` is the one meant for it). */
  function Writer({ fromEffect = 'effect' }: { readonly fromEffect?: WriteMode }) {
    const { values, write } = useUrlFilters(KEYS);
    const navigate = useNavigate();
    const [adopt, setAdopt] = useState(false);
    useEffect(() => {
      if (!adopt) return;
      // once: the writer is a new function after every change of the address
      setAdopt(false);
      write({ state: 'adopted', view: 'v2' }, fromEffect);
    }, [adopt, write, fromEffect]);
    return (
      <>
        <output data-testid="probe">{JSON.stringify(values)}</output>
        <button
          type="button"
          data-testid="many"
          onClick={() => write({ q: 'büro', state: 'open', owner: 'me', tab: null, old: '' })}
        />
        <button type="button" data-testid="view" onClick={() => write({ view: 'v1', state: null, q: null }, 'push')} />
        <button type="button" data-testid="replace" onClick={() => write({ state: 'closed' }, 'replace')} />
        <button type="button" data-testid="adopt" onClick={() => setAdopt(true)} />
        <button type="button" data-testid="back" onClick={() => void navigate(-1)} />
      </>
    );
  }

  it('write several keys in one change of the address, also keys that are not theirs', () => {
    mount(<Writer />, 'en', '/page?tab=all&old=1&state=closed');
    fireEvent.click(screen.getByTestId('many'));
    // one change: the query and the fragment hold all of it at once
    expect(address()).toBe('/page?state=open&owner=me#q=b%C3%BCro');
    expect(probe()).toEqual({ q: 'büro', state: 'open' });
  });

  it('add a history entry on request and replace the entry otherwise', async () => {
    mount(<Writer />, 'en', '/page?state=open#q=x');
    fireEvent.click(screen.getByTestId('view'));
    expect(address()).toBe('/page?view=v1');
    // a replaced entry: "back" does not return to it
    fireEvent.click(screen.getByTestId('replace'));
    expect(address()).toBe('/page?view=v1&state=closed');
    fireEvent.click(screen.getByTestId('back'));
    // the pushed step is undone: the address of before the view
    await waitFor(() => expect(address()).toBe('/page?state=open#q=x'));
  });

  describe('under the router of the app', () => {
    // The app runs a data router (`RouterProvider`, `ui/shell/App.tsx`), which takes the `flushSync` of a navigation;
    // the `MemoryRouter` of the harness ignores it. So the way a write reaches the router is checked here, under the
    // app's router kind and flags: what the router's subscribers are told, and what React says about it.
    const LIFECYCLE = 'flushSync was called from inside a lifecycle method';

    function inApp(node: ReactNode, at: string) {
      const router = createMemoryRouter([{ path: '*', element: node }], {
        initialEntries: [at],
        future: ROUTER_FUTURE,
      });
      const told: { readonly flushSync: boolean; readonly action: string }[] = [];
      router.subscribe((state, { flushSync }) => told.push({ flushSync, action: state.historyAction }));
      render(<RouterProvider router={router} future={PROVIDER_FUTURE} />);
      const at_ = () => `${router.state.location.pathname}${router.state.location.search}${router.state.location.hash}`;
      return { told, address: at_ };
    }
    /** What React logged about a synchronous update at a wrong time. */
    const complaints = (logged: { readonly mock: { readonly calls: readonly (readonly unknown[])[] } }) =>
      logged.mock.calls.filter((call) => String(call[0]).includes(LIFECYCLE));

    it('apply a change at once: replacing the history entry by default, adding one on request', () => {
      const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
      const { told, address: at } = inApp(<Writer />, '/page?state=open#q=x');
      fireEvent.click(screen.getByTestId('replace'));
      expect(told).toEqual([{ flushSync: true, action: 'REPLACE' }]);
      // at once: the address and what the hook reads follow the event, not a later render
      expect(at()).toBe('/page?state=closed#q=x');
      expect(probe()).toEqual({ q: 'x', state: 'closed' });
      fireEvent.click(screen.getByTestId('view'));
      expect(told.at(-1)).toEqual({ flushSync: true, action: 'PUSH' });
      expect(at()).toBe('/page?view=v1');
      // the mode not named is `replace`
      fireEvent.click(screen.getByTestId('many'));
      expect(told.at(-1)).toEqual({ flushSync: true, action: 'REPLACE' });
      expect(at()).toBe('/page?view=v1&state=open&owner=me#q=b%C3%BCro');
      expect(told).toHaveLength(3);
      expect(complaints(logged)).toEqual([]);
    });

    it('write from an effect without a synchronous update, which React refuses there', async () => {
      const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
      const { told, address: at } = inApp(<Writer />, '/page?state=open');
      fireEvent.click(screen.getByTestId('adopt'));
      await waitFor(() => expect(at()).toBe('/page?state=adopted&view=v2'));
      expect(told).toEqual([{ flushSync: false, action: 'REPLACE' }]);
      await waitFor(() => expect(probe()).toEqual({ q: '', state: 'adopted' }));
      expect(complaints(logged)).toEqual([]);
    });

    it('would make React complain with the mode of an event in an effect', async () => {
      const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
      const { told, address: at } = inApp(<Writer fromEffect="replace" />, '/page?state=open');
      fireEvent.click(screen.getByTestId('adopt'));
      await waitFor(() => expect(at()).toBe('/page?state=adopted&view=v2'));
      // (the effect may run again before its own state settles: every write of it is told the same way)
      expect(told.length).toBeGreaterThan(0);
      expect(new Set(told.map((entry) => `${entry.action} ${entry.flushSync}`))).toEqual(new Set(['REPLACE true']));
      // the reason the mode `effect` exists
      expect(complaints(logged).length).toBeGreaterThan(0);
    });
  });
});

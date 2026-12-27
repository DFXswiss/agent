// ADR-455 section 3 in jsdom: "Labels" of the organization (create, rename, recolor, archive, refusals) and the label
// picker of a task (LabelsDialog.tsx).
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import type { Label } from '../../src/core/tasks/labels';
import { I18nProvider } from '../../src/ui/i18n';
import { LabelPicker, LabelsDialog } from '../../src/ui/screens/tasks/LabelsDialog';
import { accept, entry, label, mount, ticketWorld } from './ticketing-kit';

describe('the labels of the organization', () => {
  it('lists, creates, changes and archives labels and explains refusals', async () => {
    const { t } = await ticketWorld();
    label(t, 10, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug', color: 'red' });
    label(t, 11, '8a1cee43-6cba-7c14-889a-1883c9d886fc', { name: 'Old', archived: true });
    let refuse: HubError | null = new HubError('forbidden', 403);
    const answer = accept(t.org, 20);
    const written: unknown[] = [];
    t.client.on('POST /v1/events', (body) => {
      if (refuse !== null) throw refuse;
      written.push(body);
      return answer();
    });
    const close = vi.fn();
    mount(t, <LabelsDialog org={t.org} onClose={close} />);
    const items = () => screen.getAllByTestId('labels.item').filter((node) => node.hasAttribute('data-label'));
    expect(items().map((node) => node.getAttribute('data-label'))).toEqual([
      '2804bad6-fe94-7a55-8f18-b2b37e300919',
      '8a1cee43-6cba-7c14-889a-1883c9d886fc',
    ]);
    // the labels' newest versions are read from the hub first: no change meanwhile
    expect(screen.getByTestId('labels.loading').textContent).toBe('Reading the newest version from the hub …');
    expect(within(items()[0]!).getByTestId('labels.item.name')).toBeDisabled();
    await waitFor(() => expect(screen.queryByTestId('labels.loading')).toBeNull());
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain('kinds=label.profile');
    const bug = () => items()[0]!;
    expect(within(bug()).getByTestId('labels.item.name')).toHaveValue('Bug');
    expect(within(bug()).getByTestId('labels.item.color')).toHaveValue('red');
    expect(within(items()[1]!).getByTestId('labels.item.color')).toHaveValue('');
    expect(within(items()[1]!).getByTestId('labels.item.archived')).toBeChecked();

    // unchanged: nothing to save; a change, then back again
    const save = () => within(bug()).getByTestId('labels.item.save');
    expect(save()).toBeDisabled();
    fireEvent.change(within(bug()).getByTestId('labels.item.color'), { target: { value: '' } });
    expect(save()).toBeEnabled();
    fireEvent.change(within(bug()).getByTestId('labels.item.color'), { target: { value: 'red' } });
    expect(save()).toBeDisabled();
    fireEvent.change(within(bug()).getByTestId('labels.item.name'), { target: { value: '   ' } });
    expect(save()).toBeDisabled();

    // a refused write, a name that is too long, then a rename with a new color, archived
    fireEvent.change(within(bug()).getByTestId('labels.item.name'), { target: { value: 'Defect' } });
    fireEvent.change(within(bug()).getByTestId('labels.item.color'), { target: { value: 'blue' } });
    fireEvent.click(within(bug()).getByTestId('labels.item.archived'));
    fireEvent.click(save());
    expect(await within(bug()).findByTestId('labels.item.error')).toHaveAttribute('data-code', 'forbidden');
    expect(within(bug()).getByTestId('labels.item.error')).toHaveTextContent('could not be saved');
    refuse = null;
    fireEvent.change(within(bug()).getByTestId('labels.item.name'), { target: { value: 'x'.repeat(51) } });
    fireEvent.click(save());
    await waitFor(() =>
      expect(within(bug()).getByTestId('labels.item.error')).toHaveAttribute('data-code', 'request_invalid'),
    );
    expect(within(bug()).getByTestId('labels.item.error')).toHaveTextContent('1 to 50 characters');
    // the name of another label (any case, also an archived one) is refused
    fireEvent.change(within(bug()).getByTestId('labels.item.name'), { target: { value: 'old' } });
    fireEvent.click(save());
    await waitFor(() =>
      expect(within(bug()).getByTestId('labels.item.error')).toHaveAttribute('data-code', 'duplicate'),
    );
    expect(within(bug()).getByTestId('labels.item.error')).toHaveTextContent('has this name already');
    fireEvent.change(within(bug()).getByTestId('labels.item.name'), { target: { value: 'Defect' } });
    fireEvent.click(save());
    await waitFor(() => expect(written).toHaveLength(1));
    await waitFor(() => expect(within(bug()).queryByTestId('labels.item.error')).toBeNull());

    // the store reads the newer label.profile: its form starts from the new state
    act(() =>
      putEvents(t.store, t.org, [
        entry(
          t,
          t.org,
          30,
          { kind: 'label.profile', ref: '2804bad6-fe94-7a55-8f18-b2b37e300919' },
          { name: 'Defect', color: 'blue', archived: true },
        ),
      ]),
    );
    const defect = items().find((node) => node.getAttribute('data-label') === '2804bad6-fe94-7a55-8f18-b2b37e300919')!;
    expect(within(defect).getByTestId('labels.item.name')).toHaveValue('Defect');
    expect(within(defect).getByTestId('labels.item.save')).toBeDisabled();

    // a new label: empty form, saved, then empty again
    const fresh = () => screen.getByTestId('labels.new');
    expect(within(fresh()).getByTestId('labels.new.save')).toBeDisabled();
    fireEvent.change(within(fresh()).getByTestId('labels.new.name'), { target: { value: 'Docs' } });
    fireEvent.change(within(fresh()).getByTestId('labels.new.color'), { target: { value: 'green' } });
    fireEvent.click(within(fresh()).getByTestId('labels.new.save'));
    await waitFor(() => expect(written).toHaveLength(2));
    await waitFor(() => expect(within(fresh()).getByTestId('labels.new.name')).toHaveValue(''));
    expect(within(fresh()).getByTestId('labels.new.color')).toHaveValue('');

    fireEvent.click(screen.getByTestId('labels.close'));
    expect(close).toHaveBeenCalledTimes(1);
  });

  it('refuses a label whose newest version is locked with its text, and sends nothing', async () => {
    const { t } = await ticketWorld();
    label(t, 10, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug' });
    putEvents(t.store, t.org, [
      {
        ...entry(t, t.org, 11, { kind: 'label.profile', ref: '2804bad6-fe94-7a55-8f18-b2b37e300919' }, null),
        status: 'locked',
        body: null,
      },
    ]);
    t.client.on('POST /v1/events', accept(t.org, 20));
    mount(t, <LabelsDialog org={t.org} onClose={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId('labels.loading')).toBeNull());
    const bug = screen
      .getAllByTestId('labels.item')
      .find((node) => node.getAttribute('data-label') === '2804bad6-fe94-7a55-8f18-b2b37e300919')!;
    fireEvent.change(within(bug).getByTestId('labels.item.name'), { target: { value: 'Defect' } });
    fireEvent.click(within(bug).getByTestId('labels.item.save'));
    await waitFor(() =>
      expect(within(bug).getByTestId('labels.item.error')).toHaveAttribute('data-code', 'label_locked'),
    );
    expect(within(bug).getByTestId('labels.item.error').textContent).toBe(
      'Its newest version cannot be read here – it is sealed with a key this browser does not hold, or it does not fit the format this browser knows – so it cannot be changed here.',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('offers no change while the newest versions cannot be read, and says when the hub lacks the kind', async () => {
    const { t } = await ticketWorld();
    label(t, 10, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug' });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    const first = mount(t, <LabelsDialog org={t.org} onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByTestId('labels.load-error')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.getByTestId('labels.load-error').textContent).toBe(
      'The newest version could not be read: Service unavailable',
    );
    const bug = () =>
      screen
        .getAllByTestId('labels.item')
        .find((node) => node.getAttribute('data-label') === '2804bad6-fe94-7a55-8f18-b2b37e300919')!;
    expect(within(bug()).getByTestId('labels.item.name')).toBeDisabled();
    first.view.unmount();

    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 403);
    });
    mount(t, <LabelsDialog org={t.org} onClose={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId('labels.loading')).toBeNull());
    fireEvent.change(within(screen.getByTestId('labels.new')).getByTestId('labels.new.name'), {
      target: { value: 'Docs' },
    });
    fireEvent.click(within(screen.getByTestId('labels.new')).getByTestId('labels.new.save'));
    await waitFor(() =>
      expect(screen.getByTestId('labels.new.error')).toHaveAttribute('data-code', 'ticketing_unsupported'),
    );
    expect(screen.getByTestId('labels.new.error').textContent).toBe('The hub does not support this yet.');
  });

  it('lists many labels ten at a time, narrowed by a search', async () => {
    const { t } = await ticketWorld();
    for (let index = 0; index < 25; index += 1) {
      label(t, 100 + index, `0190f000-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`, {
        name: `Label ${String(index).padStart(2, '0')}`,
      });
    }
    mount(t, <LabelsDialog org={t.org} onClose={vi.fn()} />);
    const shown = () => screen.getAllByTestId('labels.item').filter((node) => node.hasAttribute('data-label'));
    expect(shown()).toHaveLength(10);
    expect(screen.getByTestId('labels.picker.more')).toHaveTextContent('Showing 10 of 25');
    fireEvent.change(screen.getByTestId('labels.picker.search'), { target: { value: 'label 24' } });
    expect(shown().map((node) => within(node).getByTestId('labels.item.name'))).toHaveLength(1);
    expect(within(shown()[0]!).getByTestId('labels.item.name')).toHaveValue('Label 24');
  });
});

describe('the label picker', () => {
  const LABELS: Label[] = [
    { id: '2804bad6-fe94-7a55-8f18-b2b37e300919', name: 'Bug', color: 'red', archived: false },
    { id: '8a1cee43-6cba-7c14-889a-1883c9d886fc', name: 'Docs', color: null, archived: false },
    { id: '10dacdcc-fe87-77dc-8064-d57442e6fa7a', name: 'Old', color: 'gray', archived: true },
  ];

  function Picker({ labels, initial }: { labels: readonly Label[]; initial: readonly string[] }) {
    const [chosen, setChosen] = useState(initial);
    return (
      <I18nProvider value={createI18n('en')}>
        <LabelPicker labels={labels} chosen={chosen} onChange={setChosen} disabled={false} testId="pick" />
        <output data-testid="out">{chosen.join()}</output>
      </I18nProvider>
    );
  }

  it('offers the labels not archived and the archived ones the task holds', () => {
    const view = render(<Picker labels={LABELS} initial={[]} />);
    expect(screen.getByTestId('pick')).toHaveAccessibleName('Labels');
    expect(screen.getAllByTestId('pick.option').map((node) => node.getAttribute('data-label'))).toEqual([
      '2804bad6-fe94-7a55-8f18-b2b37e300919',
      '8a1cee43-6cba-7c14-889a-1883c9d886fc',
    ]);
    fireEvent.click(screen.getAllByTestId('pick.option')[1]!);
    fireEvent.click(screen.getAllByTestId('pick.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent(
      '8a1cee43-6cba-7c14-889a-1883c9d886fc,2804bad6-fe94-7a55-8f18-b2b37e300919',
    );
    fireEvent.click(screen.getAllByTestId('pick.option')[1]!);
    expect(screen.getByTestId('out')).toHaveTextContent(/^2804bad6-fe94-7a55-8f18-b2b37e300919$/);
    view.unmount();

    const held = render(<Picker labels={LABELS} initial={['10dacdcc-fe87-77dc-8064-d57442e6fa7a']} />);
    expect(screen.getByTestId('pick')).toHaveTextContent('Old (archived)');
    expect(screen.getAllByTestId('pick.option')).toHaveLength(3);
    held.unmount();

    // every label archived: said as such, not as an organization without labels
    const archived = render(<Picker labels={[LABELS[2]!]} initial={[]} />);
    expect(screen.queryByTestId('pick')).toBeNull();
    expect(screen.getByTestId('pick.none')).toHaveTextContent(
      'Every label of the organization is archived; restore one under "Manage labels".',
    );
    archived.unmount();

    render(<Picker labels={[]} initial={[]} />);
    expect(screen.getByTestId('pick.none')).toHaveTextContent('The organization has no labels yet.');
  });

  it('offers many labels ten at a time, narrowed by a search; a chosen one stays chosen', () => {
    const many: Label[] = Array.from({ length: 25 }, (_, index) => ({
      id: `m${index}`,
      name: `Label ${String(index).padStart(2, '0')}`,
      color: null,
      archived: false,
    }));
    render(<Picker labels={many} initial={['m24']} />);
    expect(screen.getAllByTestId('pick.option')).toHaveLength(10);
    expect(screen.getByTestId('pick.picker.more')).toHaveTextContent('Showing 10 of 25');
    // the chosen label is not among the first ten, and the search hides it: it stays named
    fireEvent.change(screen.getByTestId('pick.picker.search'), { target: { value: 'no such label' } });
    expect(screen.queryAllByTestId('pick.option')).toHaveLength(0);
    expect(screen.getByTestId('pick.picker.chosen')).toHaveTextContent('Chosen (1): Label 24');
    fireEvent.change(screen.getByTestId('pick.picker.search'), { target: { value: 'label 24' } });
    expect(screen.getAllByTestId('pick.option').map((node) => node.getAttribute('data-label'))).toEqual(['m24']);
    expect(screen.getAllByTestId('pick.option')[0]).toBeChecked();
    fireEvent.click(screen.getAllByTestId('pick.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent(/^$/);
    expect(screen.queryByTestId('pick.picker.chosen')).toBeNull();
  });
});

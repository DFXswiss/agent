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
    label(t, 10, 'l1', { name: 'Bug', color: 'red' });
    label(t, 11, 'l2', { name: 'Old', archived: true });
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
    const items = () => screen.getAllByTestId('labels.item').filter((node) => node.tagName === 'LI');
    expect(items().map((node) => node.getAttribute('data-label'))).toEqual(['l1', 'l2']);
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
        entry(t, t.org, 30, { kind: 'label.profile', ref: 'l1' }, { name: 'Defect', color: 'blue', archived: true }),
      ]),
    );
    const defect = items().find((node) => node.getAttribute('data-label') === 'l1')!;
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
});

describe('the label picker', () => {
  const LABELS: Label[] = [
    { id: 'l1', name: 'Bug', color: 'red', archived: false },
    { id: 'l2', name: 'Docs', color: null, archived: false },
    { id: 'l3', name: 'Old', color: 'gray', archived: true },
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
    expect(screen.getAllByTestId('pick.option').map((node) => node.getAttribute('data-label'))).toEqual(['l1', 'l2']);
    fireEvent.click(screen.getAllByTestId('pick.option')[1]!);
    fireEvent.click(screen.getAllByTestId('pick.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent('l2,l1');
    fireEvent.click(screen.getAllByTestId('pick.option')[1]!);
    expect(screen.getByTestId('out')).toHaveTextContent(/^l1$/);
    view.unmount();

    const held = render(<Picker labels={LABELS} initial={['l3']} />);
    expect(screen.getByTestId('pick')).toHaveTextContent('Old (archived)');
    expect(screen.getAllByTestId('pick.option')).toHaveLength(3);
    held.unmount();

    render(<Picker labels={[LABELS[2]!]} initial={[]} />);
    expect(screen.queryByTestId('pick')).toBeNull();
    expect(screen.getByTestId('pick.none')).toHaveTextContent('The organization has no labels yet.');
  });
});

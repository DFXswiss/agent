// ADR-455 sections 2 and 3 in jsdom: the field kit (hooks, inputs, value texts and hints, label chips), "Fields of this
// topic" (FieldsDialog) and the custom fields and labels of the task page (TaskCustomFields).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { type ReactNode, useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { openEvent } from '../../src/core/crypto/event';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { createI18n } from '../../src/core/i18n';
import { epochKey, ORG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import type { FieldDef, FieldValue } from '../../src/core/tasks/fields';
import { filterKey } from '../../src/core/tasks/filters';
import { loadTasks } from '../../src/core/tasks/list';
import type { Label } from '../../src/core/tasks/labels';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskCustomFields } from '../../src/ui/screens/task/TaskCustomFields';
import { FieldsDialog } from '../../src/ui/screens/tasks/FieldsDialog';
import {
  FieldInput,
  LabelChips,
  labelClass,
  type RawValue,
  rawOf,
  selectLabelsOf,
  useDefsByTopic,
  useFieldDefs,
  useLabels,
  useLabelsOf,
  useNewest,
  useTaskFieldSet,
  valueError,
  valueHints,
  valueText,
} from '../../src/ui/screens/tasks/fieldkit';
import { taskRow, type TaskWorld } from '../core/tasks/world';
import {
  accept,
  defs,
  entry,
  fieldSet,
  label,
  mount,
  OTHER,
  STRANGER,
  TASK,
  ticketWorld,
  TOPIC,
  TOPIC2,
} from './ticketing-kit';

const tt = (key: string, params?: Readonly<Record<string, string | number>>) =>
  params === undefined ? key : `${key} ${JSON.stringify(params)}`;

const PRIO: FieldDef = {
  id: 'f-prio',
  name: 'Priority',
  type: 'single',
  options: [
    { id: 'o-a', label: 'Low' },
    { id: 'o-b', label: 'High', archived: true },
  ],
};
const AREAS: FieldDef = {
  id: 'f-areas',
  name: 'Areas',
  type: 'multi',
  options: [
    { id: 'o-x', label: 'Web' },
    { id: 'o-y', label: 'Hub', archived: true },
  ],
};
const POINTS: FieldDef = { id: 'f-points', name: 'Points', type: 'integer', min: 0, max: 10 };
const CODE: FieldDef = { id: 'f-code', name: 'Code', type: 'text', unique: true };

describe('the field kit', () => {
  it('reads raw inputs, value texts and hints', () => {
    expect(rawOf(AREAS, ['o-x'])).toEqual(['o-x']);
    expect(rawOf(AREAS, 'o-x')).toEqual([]);
    expect(rawOf(POINTS, undefined)).toBe('');
    expect(rawOf(POINTS, ['x'])).toBe('');
    expect(rawOf(POINTS, 3)).toBe('3');
    expect(rawOf(PRIO, true)).toBe('true');

    expect(valueText(tt, null, true)).toBe('ticketing.bool.yes');
    expect(valueText(tt, null, false)).toBe('ticketing.bool.no');
    expect(valueText(tt, AREAS, ['o-x', 'o-z'])).toBe('Web, ticketing.option.unknown');
    expect(valueText(tt, null, ['o-x'])).toBe('ticketing.option.unknown');
    expect(valueText(tt, PRIO, 'o-b')).toBe('High');
    expect(valueText(tt, CODE, 'C-1')).toBe('C-1');
    expect(valueText(tt, null, 'free')).toBe('free');
    expect(valueText(tt, PRIO, 4)).toBe('4');

    expect(valueHints(POINTS, 3)).toEqual([]);
    expect(valueHints(POINTS, 30)).toEqual(['misfit']);
    expect(valueHints({ ...PRIO, archived: true }, 'o-b')).toEqual(['archived-field', 'archived-option']);
    expect(valueHints(AREAS, ['o-x', 'o-y'])).toEqual(['archived-option']);
    expect(valueHints(CODE, 'C-1')).toEqual([]);

    expect(labelClass(undefined)).toContain('bg-gray-100');
    expect(labelClass({ id: 'l', name: 'L', color: null, archived: false })).toContain('bg-gray-100');
    expect(labelClass({ id: 'l', name: 'L', color: 'red', archived: false })).toContain('bg-red-100');
  });

  it('names every locked refusal as locked, and a kind the hub lacks as not supported yet', () => {
    const title = (code: string) => `title of ${code}`;
    for (const code of ['fields_locked', 'meta_locked']) {
      expect(valueError(tt, title, code)).toBe('ticketing.value.locked');
    }
    for (const code of ['definitions_locked', 'label_locked', 'view_locked', 'locked']) {
      expect(valueError(tt, title, code)).toBe('ticketing.ref.locked');
    }
    expect(valueError(tt, title, 'ticketing_unsupported')).toBe('ticketing.unsupported');
    expect(valueError(tt, title, 'values_too_many')).toBe('ticketing.value.too-many');
    expect(valueError(tt, title, 'forbidden')).toBe('tickets.panel.failed {"reason":"title of forbidden"}');
  });

  it('selects the labels of several organizations, the same map while nothing changed', async () => {
    const { t } = await ticketWorld();
    label(t, 10, 'l1', { name: 'Bug', color: 'red' });
    const select = selectLabelsOf(`${t.org},${STRANGER}`);
    const first = select(t.store.getState());
    expect(first.get(t.org)!.map((item) => item.name)).toEqual(['Bug']);
    expect(first.get(STRANGER)).toEqual([]);
    expect(select(t.store.getState())).toBe(first);
    label(t, 11, 'l2', { name: 'Docs' });
    const second = select(t.store.getState());
    expect(second).not.toBe(first);
    expect(second.get(t.org)!.map((item) => item.name)).toEqual(['Bug', 'Docs']);
  });

  it('pulls definitions, labels and a task set through the hooks, also when a pull fails', async () => {
    const { t } = await ticketWorld();
    // the first pull of the org fails (the hooks swallow it), the stranger's scope is unknown to the hub (404)
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    defs(t, 20, TOPIC, [POINTS, CODE]);
    label(t, 21, 'l1', { name: 'Bug' });
    const row = taskRow(t, { topic_id: TOPIC }) as TaskRow;
    function Probe() {
      const all = useDefsByTopic(t.org);
      const none = useFieldDefs(t.org, null);
      const some = useFieldDefs(t.org, TOPIC);
      const labels = useLabels(t.org);
      const of = useLabelsOf([t.org, STRANGER]);
      const set = useTaskFieldSet(row);
      return (
        <p data-testid="probe">
          {[all.size, none.length, some.length, labels.length, of.get(t.org)!.length, of.get(STRANGER)!.length].join()}
          {` ${JSON.stringify(set)}`}
        </p>
      );
    }
    mount(t, <Probe />);
    // the task's set is unknown until its own task.fields were read from the hub (`task=`)
    expect(screen.getByTestId('probe')).toHaveTextContent('1,0,2,1,1,0 {"set":null,"code":null}');
    await waitFor(() =>
      expect(screen.getByTestId('probe')).toHaveTextContent('{"set":{"values":{},"labels":[]},"code":null}'),
    );
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)[0]!.target).toContain(`task=${TASK}`);
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${STRANGER}/events`).length).toBeGreaterThan(0));
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.org}/events`).length).toBeGreaterThan(0));
    act(() => fieldSet(t, 30, TASK, { 'f-points': 3 }, ['l1']));
    expect(screen.getByTestId('probe')).toHaveTextContent(
      '{"set":{"values":{"f-points":3},"labels":["l1"]},"code":null}',
    );
  });

  it('reads the set of the task page from the hub: a newer set, a failed read, a locked set', async () => {
    const { t } = await ticketWorld();
    // the bounded workgroup pull had an older set; the hub's read of the task (`task=`) brings a newer one
    fieldSet(t, 10, TASK, { 'f-points': 1 }, ['old']);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
      if (target.includes(`task=${TASK}`)) fieldSet(t, 20, TASK, { 'f-points': 2 }, ['new']);
      return { events: [], next_before: null };
    });
    const row = taskRow(t, { topic_id: TOPIC }) as TaskRow;
    function Probe({ of }: { readonly of: TaskRow }) {
      return <p data-testid="probe">{JSON.stringify(useTaskFieldSet(of))}</p>;
    }
    const first = mount(t, <Probe of={row} />);
    expect(screen.getByTestId('probe')).toHaveTextContent('{"set":null,"code":null}');
    await waitFor(() =>
      expect(screen.getByTestId('probe')).toHaveTextContent('{"set":{"values":{"f-points":2},"labels":["new"]}'),
    );
    first.view.unmount();

    // a failed read names its reason; nothing is shown as the task's values
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    const second = mount(t, <Probe of={row} />);
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('{"set":null,"code":"unavailable"}'));
    second.view.unmount();

    // the newest set is locked
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    act(() =>
      putEvents(t.store, t.wg, [
        { ...entry(t, t.wg, 40, { kind: 'task.fields', task: TASK }, null), status: 'locked', code: 'key_missing' },
      ]),
    );
    mount(t, <Probe of={row} />);
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('{"set":null,"code":"fields_locked"}'));
  });

  function Input({ def, held, initial }: { def: FieldDef; held?: FieldValue; initial: RawValue }) {
    const [value, setValue] = useState<RawValue>(initial);
    return (
      <>
        <FieldInput def={def} value={value} held={held} onChange={setValue} disabled={false} id="in" testId="in" />
        <output data-testid="out">{JSON.stringify(value)}</output>
      </>
    );
  }

  function show(node: ReactNode) {
    return render(<I18nProvider value={createI18n('en')}>{node}</I18nProvider>);
  }

  it('offers the input of each type, an archived option only where it is held', () => {
    const multi = show(<Input def={AREAS} initial={[]} />);
    expect(screen.getAllByTestId('in.option').map((node) => node.getAttribute('data-option'))).toEqual(['o-x']);
    fireEvent.click(screen.getAllByTestId('in.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent('["o-x"]');
    fireEvent.click(screen.getAllByTestId('in.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent('[]');
    multi.unmount();

    const held = show(<Input def={AREAS} held={['o-y']} initial={['o-y']} />);
    expect(screen.getAllByTestId('in.option')).toHaveLength(2);
    held.unmount();

    const single = show(<Input def={PRIO} held="o-b" initial="o-b" />);
    expect(
      within(screen.getByTestId('in'))
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['Empty', 'Low', 'High']);
    fireEvent.change(screen.getByTestId('in'), { target: { value: 'o-a' } });
    expect(screen.getByTestId('out')).toHaveTextContent('"o-a"');
    single.unmount();

    const plain = show(<Input def={{ id: 'f', name: 'F', type: 'single' }} initial="" />);
    expect(within(screen.getByTestId('in')).getAllByRole('option')).toHaveLength(1);
    plain.unmount();

    const bool = show(<Input def={{ id: 'f', name: 'F', type: 'bool' }} initial="" />);
    expect(
      within(screen.getByTestId('in'))
        .getAllByRole('option')
        .map((node) => node.getAttribute('value')),
    ).toEqual(['', 'true', 'false']);
    bool.unmount();

    const integer = show(<Input def={POINTS} initial="" />);
    expect(screen.getByTestId('in')).toHaveAttribute('type', 'number');
    expect(screen.getByTestId('in')).toHaveAttribute('inputmode', 'numeric');
    expect(screen.getByTestId('in')).toHaveAttribute('step', '1');
    expect(screen.getByTestId('in')).toHaveAttribute('min', '0');
    fireEvent.change(screen.getByTestId('in'), { target: { value: '4' } });
    expect(screen.getByTestId('out')).toHaveTextContent('"4"');
    integer.unmount();

    const date = show(<Input def={{ id: 'f', name: 'F', type: 'date' }} initial="" />);
    expect(screen.getByTestId('in')).toHaveAttribute('type', 'date');
    expect(screen.getByTestId('in')).not.toHaveAttribute('maxlength');
    date.unmount();

    show(<Input def={CODE} initial="" />);
    expect(screen.getByTestId('in')).toHaveAttribute('type', 'text');
    expect(screen.getByTestId('in')).toHaveAttribute('maxlength', '1000');
    expect(screen.getByTestId('in')).not.toHaveAttribute('inputmode');
  });

  it('shows an option the definition does not name as "Unknown option", which can be removed', () => {
    const multi = show(<Input def={AREAS} held={['o-x', 'o-gone']} initial={['o-x', 'o-gone']} />);
    const options = () =>
      screen
        .getAllByTestId('in.option')
        .map((node) => [node.getAttribute('data-option'), node.parentElement!.textContent]);
    expect(options()).toEqual([
      ['o-x', 'Web'],
      ['o-gone', 'Unknown option'],
    ]);
    fireEvent.click(screen.getAllByTestId('in.option')[1]!);
    expect(screen.getByTestId('out')).toHaveTextContent('["o-x"]');
    // removed, it is no longer offered: an unknown option is never chosen anew
    expect(options()).toEqual([['o-x', 'Web']]);
    multi.unmount();

    show(<Input def={PRIO} held="o-gone" initial="o-gone" />);
    expect(
      within(screen.getByTestId('in'))
        .getAllByRole('option')
        .map((node) => [node.getAttribute('value'), node.textContent]),
    ).toEqual([
      ['', 'Empty'],
      ['o-a', 'Low'],
      ['o-gone', 'Unknown option'],
    ]);
    expect(screen.getByTestId('in')).toHaveValue('o-gone');
    fireEvent.change(screen.getByTestId('in'), { target: { value: '' } });
    expect(screen.getByTestId('out')).toHaveTextContent('""');
  });

  it('shows label chips: unknown, archived and named ones, nothing without labels', () => {
    const labels: Label[] = [
      { id: 'l1', name: 'Bug', color: 'red', archived: false },
      { id: 'l2', name: 'Old', color: null, archived: true },
    ];
    const empty = show(<LabelChips ids={[]} labels={labels} testId="chips" />);
    expect(screen.queryByTestId('chips')).toBeNull();
    empty.unmount();
    show(<LabelChips ids={['l1', 'l2', 'l3']} labels={labels} testId="chips" />);
    expect(screen.getAllByTestId('chips.chip').map((node) => node.textContent)).toEqual([
      'Bug',
      'Old (archived)',
      'Label',
    ]);
  });
});

describe('the newest version a dialog changes (useNewest)', () => {
  const A = '0190f000-0000-7000-8000-0000000000a1';
  const B = '0190f000-0000-7000-8000-0000000000a2';

  function Probe({ steps }: { steps: readonly (readonly [string, readonly string[]])[] }) {
    const [step, setStep] = useState(0);
    const [org, refs] = steps[step]!;
    const state = useNewest(org, 'label.profile', refs);
    return (
      <>
        <p data-testid="probe">{state.status}</p>
        <button type="button" onClick={() => setStep(step + 1)} data-testid="next" />
      </>
    );
  }

  it('reads when a ref joins, never again when a ref leaves for a moment and comes back', async () => {
    const { t } = await ticketWorld();
    const reads = () => t.client.of(`GET /v1/scopes/${t.org}/events`).length;
    // A, then A gone for a moment (its event read and checked anew), A again, then B joins; then another organization
    const steps = [[A], [], [A], [A, B], [B, A, B]].map((refs) => [t.org, refs] as const);
    mount(t, <Probe steps={[...steps, [STRANGER, [A]] as const]} />);
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('ready'));
    expect(reads()).toBe(1);
    fireEvent.click(screen.getByTestId('next'));
    fireEvent.click(screen.getByTestId('next'));
    await act(async () => undefined);
    expect(screen.getByTestId('probe')).toHaveTextContent('ready');
    expect(reads()).toBe(1);
    fireEvent.click(screen.getByTestId('next'));
    expect(screen.getByTestId('probe')).toHaveTextContent('loading');
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('ready'));
    expect(reads()).toBe(2);
    fireEvent.click(screen.getByTestId('next'));
    await act(async () => undefined);
    expect(reads()).toBe(2);
    // another organization asks anew (its events cannot be read here)
    fireEvent.click(screen.getByTestId('next'));
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('error'));
    expect(t.client.of(`GET /v1/scopes/${STRANGER}/events`)).toHaveLength(1);
  });
});

describe('fields of this topic', () => {
  async function dialog(topic: string) {
    const { t } = await ticketWorld();
    defs(t, 20, TOPIC, [
      { id: 'f-points', name: 'Points', type: 'integer', min: 1, max: 5 },
      PRIO,
      CODE,
      { id: 'f-old', name: 'Old', type: 'date', archived: true },
    ]);
    const close = vi.fn();
    mount(t, <FieldsDialog org={t.org} topic={topic} topicName="Billing" onClose={close} />);
    // the topic's newest definitions are read from the hub before anything can be changed
    await waitFor(() => expect(screen.queryByTestId('fields.loading')).toBeNull());
    return { t, close };
  }

  const field = (id: string) =>
    screen.getAllByTestId('fields.field').find((node) => node.getAttribute('data-field') === id)!;

  it('edits the fields as a working copy and writes the full set', async () => {
    const { t, close } = await dialog(TOPIC);
    expect(screen.getByTestId('fields.dialog')).toHaveTextContent('Billing');
    expect(screen.queryByTestId('fields.empty')).toBeNull();
    expect(screen.getAllByTestId('fields.field')).toHaveLength(4);
    expect(screen.getByTestId('fields.save')).toBeDisabled();

    // rename, range of an integer
    fireEvent.change(within(field('f-points')).getByTestId('fields.field.name'), { target: { value: 'Story points' } });
    expect(screen.getByTestId('fields.save')).toBeEnabled();
    expect(within(field('f-points')).getByTestId('fields.field.min')).toHaveValue(1);
    fireEvent.change(within(field('f-points')).getByTestId('fields.field.min'), { target: { value: '' } });
    expect(within(field('f-points')).getByTestId('fields.field.min')).toHaveValue(null);
    fireEvent.change(within(field('f-points')).getByTestId('fields.field.max'), { target: { value: '8' } });
    expect(within(field('f-points')).getByTestId('fields.field.max')).toHaveValue(8);

    // unique text off and on
    const unique = within(field('f-code')).getByTestId('fields.field.unique');
    expect(unique).toBeChecked();
    fireEvent.click(unique);
    expect(within(field('f-code')).getByTestId('fields.field.unique')).not.toBeChecked();
    fireEvent.click(within(field('f-code')).getByTestId('fields.field.unique'));
    expect(within(field('f-code')).getByTestId('fields.field.unique')).toBeChecked();

    // archive and restore a field
    expect(field('f-old')).toHaveAttribute('data-archived', 'true');
    expect(within(field('f-old')).getByTestId('fields.field.archive')).toHaveTextContent('Restore');
    fireEvent.click(within(field('f-old')).getByTestId('fields.field.archive'));
    expect(field('f-old')).toHaveAttribute('data-archived', 'false');
    fireEvent.click(within(field('f-old')).getByTestId('fields.field.archive'));
    expect(field('f-old')).toHaveAttribute('data-archived', 'true');

    // options: rename, archive, restore, add
    const options = () => within(field('f-prio')).getAllByTestId('fields.option');
    fireEvent.change(within(options()[0]!).getByTestId('fields.option.label'), { target: { value: 'Lowest' } });
    expect(within(options()[0]!).getByTestId('fields.option.label')).toHaveValue('Lowest');
    expect(within(options()[0]!).getByTestId('fields.option.archive')).toHaveTextContent('Archive');
    fireEvent.click(within(options()[0]!).getByTestId('fields.option.archive'));
    expect(within(options()[0]!).getByTestId('fields.option.archive')).toHaveTextContent('Restore');
    fireEvent.click(within(options()[1]!).getByTestId('fields.option.archive'));
    expect(within(options()[1]!).getByTestId('fields.option.archive')).toHaveTextContent('Archive');
    const add = within(field('f-prio')).getByTestId('fields.option.add');
    expect(add).toBeDisabled();
    fireEvent.change(within(field('f-prio')).getByTestId('fields.option.new'), { target: { value: '  Mid ' } });
    fireEvent.click(add);
    expect(options()).toHaveLength(3);
    expect(within(options()[2]!).getByTestId('fields.option.label')).toHaveValue('Mid');
    expect(within(field('f-prio')).getByTestId('fields.option.new')).toHaveValue('');

    // a stored field keeps its type: shown, not offered
    for (const id of ['f-points', 'f-prio', 'f-code', 'f-old']) {
      expect(within(field(id)).queryByTestId('fields.field.type')).toBeNull();
    }
    expect(within(field('f-code')).getByTestId('fields.field.type-fixed')).toHaveTextContent('Text');

    // a new field: its type can still change - a choice another choice (options kept), an integer, a text
    expect(screen.getByTestId('fields.new.add')).toBeDisabled();
    fireEvent.change(screen.getByTestId('fields.new.name'), { target: { value: ' Area ' } });
    fireEvent.change(screen.getByTestId('fields.new.type'), { target: { value: 'multi' } });
    fireEvent.click(screen.getByTestId('fields.new.add'));
    expect(screen.getAllByTestId('fields.field')).toHaveLength(5);
    expect(screen.getByTestId('fields.new.name')).toHaveValue('');
    expect(screen.getAllByTestId('fields.field.name').at(-1)).toHaveValue('Area');
    const area = () => screen.getAllByTestId('fields.field').at(-1)!;
    fireEvent.change(within(area()).getByTestId('fields.option.new'), { target: { value: 'North' } });
    fireEvent.click(within(area()).getByTestId('fields.option.add'));
    fireEvent.change(within(area()).getByTestId('fields.field.type'), { target: { value: 'single' } });
    expect(within(area()).getAllByTestId('fields.option')).toHaveLength(1);
    fireEvent.change(within(area()).getByTestId('fields.field.type'), { target: { value: 'integer' } });
    expect(within(area()).queryAllByTestId('fields.option')).toHaveLength(0);
    expect(within(area()).getByTestId('fields.field.min')).toHaveValue(null);
    fireEvent.change(within(area()).getByTestId('fields.field.type'), { target: { value: 'text' } });
    expect(within(area()).getByTestId('fields.field.unique')).not.toBeChecked();
    fireEvent.change(within(area()).getByTestId('fields.field.type'), { target: { value: 'multi' } });
    expect(within(area()).queryAllByTestId('fields.option')).toHaveLength(0);

    // a refusal of the hub, then input that does not fit (two fields named alike), then the write
    let refuse = true;
    t.client.on('POST /v1/events', () => {
      if (refuse) throw new HubError('forbidden', 403);
      return accept(t.org)();
    });
    fireEvent.click(screen.getByTestId('fields.save'));
    expect(await screen.findByTestId('fields.error')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.getByTestId('fields.error')).toHaveTextContent('The fields could not be saved: No access');
    fireEvent.change(screen.getAllByTestId('fields.field.name').at(-1)!, { target: { value: 'points' } });
    fireEvent.change(within(field('f-points')).getByTestId('fields.field.name'), { target: { value: 'Points' } });
    expect(screen.queryByTestId('fields.error')).toBeNull();
    refuse = false;
    fireEvent.click(screen.getByTestId('fields.save'));
    expect(await screen.findByTestId('fields.error')).toHaveAttribute('data-code', 'request_invalid');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    fireEvent.change(screen.getAllByTestId('fields.field.name').at(-1)!, { target: { value: 'Area' } });
    fireEvent.click(screen.getByTestId('fields.save'));
    await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });

  it('says when a topic has no fields and closes', async () => {
    const { close } = await dialog(TOPIC2);
    expect(screen.getByTestId('fields.empty')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('fields.close'));
    expect(close).toHaveBeenCalledTimes(1);
  });

  it('is the modal dialog of the screens: labelled by its title, focus inside, Escape closes it unless saving', async () => {
    const { t, close } = await dialog(TOPIC);
    const box = screen.getByRole('dialog', { name: 'Fields of the topic Billing' });
    expect(box).toBe(screen.getByTestId('fields.dialog'));
    expect(box).toHaveAttribute('aria-modal', 'true');
    expect(box.contains(document.activeElement)).toBe(true);
    // while it is saving, Escape does not close it
    let finish: () => void = () => undefined;
    t.client.on(
      'POST /v1/events',
      () =>
        new Promise((resolve) => {
          finish = () => resolve(accept(t.org)());
        }),
    );
    fireEvent.change(within(field('f-points')).getByTestId('fields.field.name'), { target: { value: 'Effort' } });
    fireEvent.click(screen.getByTestId('fields.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(close).not.toHaveBeenCalled();
    await act(async () => finish());
    await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
    cleanup();
    // not saving: Escape closes it
    const again = await dialog(TOPIC2);
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(again.close).toHaveBeenCalledTimes(1);
  });

  it("reads the topic's newest definitions first: loading meanwhile, the newest shown, no change while unknown", async () => {
    const { t } = await ticketWorld();
    defs(t, 20, TOPIC, [PRIO]);
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let fail = false;
    t.client.on(`GET /v1/scopes/${t.org}/events`, async (_body, target) => {
      expect(target).toContain('kinds=topic.fields');
      await held;
      if (fail) throw new HubError('unavailable', 503);
      // the hub's newest version added CODE
      defs(t, 30, TOPIC, [PRIO, CODE]);
      return { events: [{ scope_seq: 30, received_at: null, event: { header: { ref: TOPIC } } }], next_before: null };
    });
    const first = mount(t, <FieldsDialog org={t.org} topic={TOPIC} topicName="Billing" onClose={vi.fn()} />);
    expect(screen.getByTestId('fields.loading').textContent).toBe('Reading the newest version from the hub …');
    expect(screen.getByTestId('fields.new.name')).toBeDisabled();
    expect(screen.getByTestId('fields.field.name')).toBeDisabled();
    expect(screen.getByTestId('fields.close')).toBeEnabled();
    await act(async () => release());
    await waitFor(() => expect(screen.queryByTestId('fields.loading')).toBeNull());
    expect(screen.getAllByTestId('fields.field').map((node) => node.getAttribute('data-field'))).toEqual([
      PRIO.id,
      CODE.id,
    ]);
    expect(screen.getByTestId('fields.new.name')).toBeEnabled();
    first.view.unmount();
    // a failed read: the reason, and nothing can be changed or saved
    fail = true;
    mount(t, <FieldsDialog org={t.org} topic={TOPIC} topicName="Billing" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByTestId('fields.load-error')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.getByTestId('fields.load-error').textContent).toBe(
      'The newest version could not be read: Service unavailable',
    );
    expect(screen.queryByTestId('fields.error')).toBeNull();
    expect(screen.getByTestId('fields.new.name')).toBeDisabled();
    expect(screen.getByTestId('fields.save')).toBeDisabled();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('writes only the change of the dialog over the newest definitions: a field added meanwhile stays', async () => {
    const { t } = await ticketWorld();
    defs(t, 20, TOPIC, [PRIO]);
    let saving = false;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      // read again on save: someone else added CODE in the meantime
      if (saving) defs(t, 30, TOPIC, [PRIO, CODE]);
      return { events: [{ scope_seq: 20, received_at: null, event: { header: { ref: TOPIC } } }], next_before: null };
    });
    t.client.on('POST /v1/events', accept(t.org));
    mount(t, <FieldsDialog org={t.org} topic={TOPIC} topicName="Billing" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId('fields.loading')).toBeNull());
    // every <label> names a control (a stored field's fixed type is text with a caption, no label of it)
    for (const node of screen.getByTestId('fields.dialog').querySelectorAll('label[for]')) {
      expect(['INPUT', 'SELECT', 'TEXTAREA']).toContain(document.getElementById(node.getAttribute('for')!)?.tagName);
    }
    fireEvent.change(screen.getByTestId('fields.field.name'), { target: { value: 'Urgency' } });
    saving = true;
    fireEvent.click(screen.getByTestId('fields.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    const sealed = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const body = JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
    expect(body).toEqual({ fields: [{ ...PRIO, name: 'Urgency' }, CODE] });
  });

  it('refuses a change of definitions whose newest version is locked, and says when the hub lacks the kind', async () => {
    const { t } = await ticketWorld();
    defs(t, 20, TOPIC, [PRIO]);
    putEvents(t.store, t.org, [
      { ...entry(t, t.org, 21, { kind: 'topic.fields', ref: TOPIC }, null), status: 'locked', body: null },
    ]);
    mount(t, <FieldsDialog org={t.org} topic={TOPIC} topicName="Billing" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId('fields.loading')).toBeNull());
    fireEvent.change(screen.getByTestId('fields.field.name'), { target: { value: 'Prio' } });
    fireEvent.click(screen.getByTestId('fields.save'));
    await waitFor(() => expect(screen.getByTestId('fields.error')).toHaveAttribute('data-code', 'definitions_locked'));
    expect(screen.getByTestId('fields.error').textContent).toBe(
      'Its newest version is sealed with a key this browser does not hold, so it cannot be changed here.',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);

    const { t: u } = await ticketWorld();
    defs(u, 20, TOPIC, [PRIO]);
    u.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 403);
    });
    cleanup();
    mount(u, <FieldsDialog org={u.org} topic={TOPIC} topicName="Billing" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId('fields.loading')).toBeNull());
    fireEvent.change(screen.getByTestId('fields.field.name'), { target: { value: 'Prio' } });
    fireEvent.click(screen.getByTestId('fields.save'));
    await waitFor(() =>
      expect(screen.getByTestId('fields.error')).toHaveAttribute('data-code', 'ticketing_unsupported'),
    );
    expect(screen.getByTestId('fields.error').textContent).toBe('The hub does not support this yet.');
  });
});

describe('the custom fields and labels of a task', () => {
  const FIELDS: FieldDef[] = [
    POINTS,
    PRIO,
    AREAS,
    CODE,
    { id: 'f-due', name: 'Due', type: 'date' },
    { id: 'f-done', name: 'Done', type: 'bool' },
    { id: 'f-old', name: 'Old', type: 'text', archived: true },
    { id: 'f-gone', name: 'Gone', type: 'text', archived: true },
  ];

  async function world(values: Record<string, unknown>, labels: readonly string[] = ['l1', 'l-unknown']) {
    const { t, research } = await ticketWorld();
    defs(t, 20, TOPIC, FIELDS);
    defs(t, 21, TOPIC2, [{ id: 'f-legacy', name: 'Legacy', type: 'text' }]);
    label(t, 22, 'l1', { name: 'Bug', color: 'red' });
    label(t, 23, 'l2', { name: 'Docs', color: 'blue' });
    label(t, 24, 'l3', { name: 'Old', archived: true });
    fieldSet(t, 30, TASK, values, labels);
    const row = taskRow(t, { state: 'idle', main_session_id: null, topic_id: TOPIC, number: 7 }) as TaskRow;
    const other = taskRow(t, { task_id: OTHER, state: 'idle', main_session_id: null, topic_id: TOPIC }) as TaskRow;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row, other], next_before: null }));
    return { t, research, row };
  }

  /** Mounts the panel and waits until the task's own set was read from the hub. */
  async function panel(t: TaskWorld, row: TaskRow, writer = true) {
    act(() => putTasks(t.store, [row]));
    const mounted = mount(t, <TaskCustomFields row={row} writer={writer} />);
    await waitFor(() => expect(screen.queryByTestId('task.custom.loading')).toBeNull());
    return mounted;
  }

  const line = (id: string) =>
    screen.getAllByTestId('task.custom.field').find((node) => node.getAttribute('data-field') === id)!;
  const hints = (id: string) =>
    within(line(id))
      .queryAllByTestId('task.custom.hint')
      .map((node) => node.getAttribute('data-hint'));

  it('shows the values with their hints, the values of other topics and the labels', async () => {
    const { t, row } = await world({
      'f-points': 20,
      'f-prio': 'o-b',
      'f-code': 'C-1',
      'f-done': true,
      'f-old': 'kept',
      'f-legacy': 'L',
      'f-mystery': 'Z',
    });
    fieldSet(t, 31, OTHER, { 'f-code': ' c-1 ' });
    await panel(t, row);
    expect(screen.getAllByTestId('task.custom.field').map((node) => node.getAttribute('data-field'))).toEqual([
      'f-points',
      'f-prio',
      'f-areas',
      'f-code',
      'f-due',
      'f-done',
      'f-old',
    ]);
    expect(within(line('f-points')).getByTestId('task.custom.value')).toHaveTextContent('20');
    expect(hints('f-points')).toEqual(['misfit']);
    expect(within(line('f-prio')).getByTestId('task.custom.value')).toHaveTextContent('High');
    expect(hints('f-prio')).toEqual(['archived-option']);
    expect(within(line('f-areas')).getByTestId('task.custom.value')).toHaveTextContent('–');
    expect(hints('f-areas')).toEqual([]);
    expect(within(line('f-done')).getByTestId('task.custom.value')).toHaveTextContent('Yes');
    expect(line('f-old')).toHaveTextContent('Old (archived)');
    expect(hints('f-old')).toEqual(['archived-field']);
    expect(within(line('f-old')).queryByTestId('task.custom.edit')).toBeNull();
    // another task of the topic holds the unique value already (trimmed, any case): opening the page scans nothing,
    // "Check uniqueness" scans the topic on request and shows it
    const topicReads = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).filter((call) => call.target.includes(`topic=${TOPIC}`));
    await act(async () => undefined);
    expect(topicReads()).toEqual([]);
    expect(hints('f-code')).toEqual([]);
    expect(within(line('f-points')).queryByTestId('task.custom.check')).toBeNull();
    const check = within(line('f-code')).getByTestId('task.custom.check');
    expect(check).toHaveAccessibleName('Check uniqueness of Code');
    fireEvent.click(check);
    await waitFor(() => expect(hints('f-code')).toEqual(['duplicate']));
    expect(topicReads().length).toBeGreaterThan(0);
    expect(within(line('f-code')).queryByTestId('task.custom.checked')).toBeNull();
    const others = screen.getAllByTestId('task.custom.other');
    expect(others.map((node) => node.textContent)).toEqual(['LegacyL', 'Unknown fieldZ']);
    expect(screen.getAllByTestId('task.labels.chips.chip').map((node) => node.textContent)).toEqual(['Bug', 'Label']);
    expect(screen.queryByTestId('task.labels.empty')).toBeNull();
  });

  it('shows "not unique" from the tasks of the topic the browser holds, and says when a check finds none', async () => {
    const { t, row } = await world({ 'f-code': 'C-1' });
    fieldSet(t, 31, OTHER, { 'f-code': 'c-1' });
    // the topic's list is in the store already (read by another screen): the hint shows without a scan
    await loadTasks(t.context, t.wg, filterKey({ topic: TOPIC }));
    const reads = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).length;
    await panel(t, row);
    await waitFor(() => expect(hints('f-code')).toEqual(['duplicate']));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(reads);
    // the other task's value changes: no longer held twice; the check confirms it over the whole topic
    act(() => fieldSet(t, 32, OTHER, { 'f-code': 'C-2' }));
    await waitFor(() => expect(hints('f-code')).toEqual([]));
    fireEvent.click(within(line('f-code')).getByTestId('task.custom.check'));
    expect(within(line('f-code')).getByTestId('task.custom.check')).toHaveTextContent('Checking …');
    expect(within(line('f-code')).getByTestId('task.custom.check')).toHaveAccessibleName('Checking …');
    expect(await within(line('f-code')).findByTestId('task.custom.checked')).toHaveTextContent(
      'No other task of the topic holds this value.',
    );
    expect(within(line('f-code')).getByTestId('task.custom.check')).toHaveTextContent('Check uniqueness');
    // a new value: the old result no longer applies
    act(() => fieldSet(t, 33, TASK, { 'f-code': 'C-7' }));
    await waitFor(() => expect(within(line('f-code')).queryByTestId('task.custom.checked')).toBeNull());
  });

  it('says when a check could not read every task of the topic', async () => {
    const { t, row } = await world({ 'f-code': 'C-1' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    await panel(t, row);
    fireEvent.click(within(line('f-code')).getByTestId('task.custom.check'));
    expect(await within(line('f-code')).findByTestId('task.custom.checked')).toHaveTextContent(
      'Not every task of the topic could be read, so the value could not be checked.',
    );
    expect(hints('f-code')).toEqual([]);
  });

  it('edits a value: saves, refuses what does not fit, a duplicate and a failed write, cancels', async () => {
    const { t, row } = await world({ 'f-points': 2, 'f-prio': 'o-b', 'f-code': 'C-1' });
    fieldSet(t, 31, OTHER, { 'f-code': 'C-9' });
    let refuse = false;
    t.client.on('POST /v1/events', () => {
      if (refuse) throw new HubError('forbidden', 403);
      return accept(t.wg)();
    });
    await panel(t, row);
    const edit = (id: string) => fireEvent.click(within(line(id)).getByTestId('task.custom.edit'));
    const input = (id: string) => within(line(id)).getByTestId('task.custom.input');
    const save = (id: string) => fireEvent.click(within(line(id)).getByTestId('task.custom.save'));

    // the integer: a valid value is written as the full set
    expect(within(line('f-points')).getByTestId('task.custom.edit')).toHaveAccessibleName('Edit Points');
    edit('f-points');
    expect(input('f-points')).toHaveValue(2);
    fireEvent.change(input('f-points'), { target: { value: '5' } });
    save('f-points');
    await waitFor(() => expect(within(line('f-points')).queryByTestId('task.custom.input')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(1);

    // a value out of range is refused before anything is sent; cancel leaves the form
    edit('f-points');
    fireEvent.change(input('f-points'), { target: { value: '11' } });
    // the form leaves the range to the field's own check (`noValidate`), so the click submits
    save('f-points');
    expect(await within(line('f-points')).findByTestId('task.custom.error')).toHaveAttribute(
      'data-code',
      'request_invalid',
    );
    expect(within(line('f-points')).getByTestId('task.custom.error')).toHaveTextContent('does not fit');
    fireEvent.click(within(line('f-points')).getByTestId('task.custom.cancel'));
    expect(within(line('f-points')).queryByTestId('task.custom.input')).toBeNull();
    // "Edit" again clears the error
    edit('f-points');
    expect(within(line('f-points')).queryByTestId('task.custom.error')).toBeNull();
    fireEvent.click(within(line('f-points')).getByTestId('task.custom.cancel'));

    // the single choice keeps the archived option the task holds
    edit('f-prio');
    expect(
      within(input('f-prio'))
        .getAllByRole('option')
        .map((node) => node.getAttribute('value')),
    ).toEqual(['', 'o-a', 'o-b']);
    fireEvent.click(within(line('f-prio')).getByTestId('task.custom.cancel'));

    // a unique text another task holds is refused; a free one is written
    edit('f-code');
    fireEvent.change(input('f-code'), { target: { value: 'c-9' } });
    save('f-code');
    expect(await within(line('f-code')).findByTestId('task.custom.error')).toHaveAttribute('data-code', 'duplicate');
    expect(within(line('f-code')).getByTestId('task.custom.error')).toHaveTextContent('already');
    fireEvent.change(input('f-code'), { target: { value: 'C-2' } });
    save('f-code');
    await waitFor(() => expect(within(line('f-code')).queryByTestId('task.custom.input')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(2);

    // clearing a unique text needs no check; a refused write keeps the form with the reason
    refuse = true;
    edit('f-code');
    fireEvent.change(input('f-code'), { target: { value: '' } });
    save('f-code');
    expect(await within(line('f-code')).findByTestId('task.custom.error')).toHaveAttribute('data-code', 'forbidden');
    expect(within(line('f-code')).getByTestId('task.custom.input')).toBeInTheDocument();
  });

  it('clears the value of an archived field, which takes no new value', async () => {
    const { t, row } = await world({ 'f-old': 'kept', 'f-points': 3 });
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    expect(within(line('f-old')).queryByTestId('task.custom.edit')).toBeNull();
    const clear = within(line('f-old')).getByTestId('task.custom.clear');
    expect(clear).toHaveAccessibleName('Clear Old');
    fireEvent.click(clear);
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    await waitFor(() => expect(within(line('f-old')).getByTestId('task.custom.clear')).toBeEnabled());
    expect(within(line('f-old')).queryByTestId('task.custom.error')).toBeNull();
  });

  it('shows locked values, offers no edit and refuses a write when the newest set is locked', async () => {
    const { t, row } = await world({ 'f-points': 2 });
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    expect(within(line('f-points')).getByTestId('task.custom.value')).toHaveTextContent('2');
    // the newest set arrives locked (live): the values are unknown, nothing is shown as them and nothing can change
    act(() =>
      putEvents(t.store, t.wg, [
        {
          ...entry(t, t.wg, 40, { kind: 'task.fields', task: TASK }, null),
          status: 'locked',
          code: 'key_missing',
        },
      ]),
    );
    expect(screen.getByTestId('task.custom.locked')).toHaveTextContent('locked');
    expect(screen.queryByTestId('task.labels.edit')).toBeNull();
    expect(screen.queryAllByTestId('task.custom.field')).toHaveLength(0);
    expect(screen.queryAllByTestId('task.custom.edit')).toHaveLength(0);
    expect(screen.queryByTestId('task.custom.empty')).toBeNull();
    expect(screen.queryByTestId('task.labels.empty')).toBeNull();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('writes nothing when the set became locked at the hub between showing and saving', async () => {
    const { t, row } = await world({ 'f-points': 2 });
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    fireEvent.click(within(line('f-points')).getByTestId('task.custom.edit'));
    fireEvent.change(within(line('f-points')).getByTestId('task.custom.input'), { target: { value: '3' } });
    // the read before the write brings a locked newest set
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      putEvents(t.store, t.wg, [
        { ...entry(t, t.wg, 41, { kind: 'task.fields', task: TASK }, null), status: 'locked', code: 'key_missing' },
      ]);
      return { events: [], next_before: null };
    });
    fireEvent.click(within(line('f-points')).getByTestId('task.custom.save'));
    expect(await screen.findByTestId('task.custom.locked')).toBeInTheDocument();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('shows "Loading" until the set is read and names a failed read', async () => {
    const { t, row } = await world({ 'f-points': 2 }, ['l1']);
    let fail = true;
    let release = () => undefined as void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, async () => {
      await held;
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: null };
    });
    act(() => putTasks(t.store, [row]));
    const first = mount(t, <TaskCustomFields row={row} writer />);
    // the bounded pull's values are not shown as the task's, and nothing can be edited yet
    expect(screen.getByTestId('task.custom.loading')).toHaveTextContent('Loading');
    expect(screen.queryAllByTestId('task.custom.field')).toHaveLength(0);
    expect(screen.queryByTestId('task.labels.edit')).toBeNull();
    expect(screen.queryByTestId('task.labels.chips')).toBeNull();
    release();
    const failed = await screen.findByTestId('task.custom.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('task.labels.edit')).toBeNull();
    first.view.unmount();
    fail = false;
    await panel(t, row);
    expect(screen.getByTestId('task.labels.edit')).toBeInTheDocument();
  });

  it('offers a reader no "Clear" of an archived field', async () => {
    const { t, row } = await world({ 'f-old': 'kept' });
    await panel(t, row, false);
    expect(within(line('f-old')).queryByTestId('task.custom.clear')).toBeNull();
  });

  it('writes no unique text when not every task of the topic could be read', async () => {
    const { t, row } = await world({ 'f-code': 'C-1' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    await panel(t, row);
    fireEvent.click(within(line('f-code')).getByTestId('task.custom.edit'));
    fireEvent.change(within(line('f-code')).getByTestId('task.custom.input'), { target: { value: 'C-2' } });
    fireEvent.click(within(line('f-code')).getByTestId('task.custom.save'));
    const error = await within(line('f-code')).findByTestId('task.custom.error');
    expect(error).toHaveAttribute('data-code', 'unique_unchecked');
    expect(error).toHaveTextContent('could not be checked for uniqueness. Nothing was saved');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('edits the labels, reports refusals and opens the dialogs', async () => {
    const { t, row } = await world({ 'f-points': 2 }, ['l3']);
    let refuse: HubError | null = new HubError('forbidden', 403);
    t.client.on('POST /v1/events', () => {
      if (refuse !== null) throw refuse;
      return accept(t.wg)();
    });
    await panel(t, row);
    expect(screen.getAllByTestId('task.labels.chips.chip').map((node) => node.textContent)).toEqual(['Old (archived)']);
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    expect(screen.queryByTestId('task.labels.chips')).toBeNull();
    expect(screen.queryByTestId('task.labels.edit')).toBeNull();
    const options = () => screen.getAllByTestId('task.labels.picker.option');
    expect(options().map((node) => node.getAttribute('data-label'))).toEqual(['l1', 'l2', 'l3']);
    fireEvent.click(options()[0]!);
    fireEvent.click(options()[2]!);
    fireEvent.click(screen.getByTestId('task.labels.save'));
    expect(await screen.findByTestId('task.labels.error')).toHaveAttribute('data-code', 'forbidden');
    refuse = null;
    fireEvent.click(screen.getByTestId('task.labels.save'));
    await waitFor(() => expect(screen.queryByTestId('task.labels.picker')).toBeNull());
    expect(screen.queryByTestId('task.labels.error')).toBeNull();
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    fireEvent.click(screen.getByTestId('task.labels.cancel'));
    expect(screen.queryByTestId('task.labels.picker')).toBeNull();

    // "Fields of this topic" and "Manage labels" (one dialog at a time)
    fireEvent.click(screen.getByTestId('task.custom.define'));
    expect(screen.getByTestId('fields.dialog')).toHaveTextContent('Billing');
    expect(screen.queryByTestId('task.custom.define')).toBeNull();
    expect(screen.queryByTestId('task.labels.manage')).toBeNull();
    fireEvent.click(screen.getByTestId('fields.close'));
    fireEvent.click(screen.getByTestId('task.labels.manage'));
    expect(screen.getByTestId('labels.dialog')).toBeInTheDocument();
    expect(screen.queryByTestId('task.custom.define')).toBeNull();
    fireEvent.click(screen.getByTestId('labels.close'));
    expect(screen.queryByTestId('labels.dialog')).toBeNull();
  });

  it('explains labels a task cannot take (a held text that no longer fits)', async () => {
    const { t, row } = await world({ 'f-legacy': 'two\nlines' }, []);
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    expect(screen.getByTestId('task.labels.empty')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    expect(screen.queryByTestId('task.labels.empty')).toBeNull();
    fireEvent.click(screen.getByTestId('task.labels.save'));
    // the real cause: the held text, not the number of labels
    const error = await screen.findByTestId('task.labels.error');
    expect(error).toHaveAttribute('data-code', 'text_invalid');
    expect(error).toHaveTextContent(
      'Nothing was saved: a text value of this task has several lines or more than 1000 characters. Correct it first.',
    );
    expect(error).not.toHaveTextContent('at most 20 labels');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('names too many labels, and a set the hub refuses, each by its cause', async () => {
    const many = Array.from(
      { length: 21 },
      (_, index) => `0190f000-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`,
    );
    const { t, row } = await world({}, many);
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    fireEvent.click(screen.getByTestId('task.labels.save'));
    const error = await screen.findByTestId('task.labels.error');
    expect(error).toHaveAttribute('data-code', 'labels_too_many');
    expect(error).toHaveTextContent('A task carries at most 20 labels.');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // a set the hub refuses as invalid: said as such, not as too many labels
    const { t: u, row: other } = await world({}, []);
    u.client.on('POST /v1/events', () => {
      throw new HubError('request_invalid', 400);
    });
    cleanup();
    await panel(u, other);
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    fireEvent.click(screen.getByTestId('task.labels.save'));
    const refused = await screen.findByTestId('task.labels.error');
    expect(refused).toHaveAttribute('data-code', 'request_invalid');
    expect(refused).toHaveTextContent("The labels could not be saved: the task's set was not valid");
  });

  it('is read-only to a reader and explains a task without a topic or without fields', async () => {
    const { t } = await world({});
    const loose = taskRow(t, { state: 'idle', main_session_id: null, topic_id: null }) as TaskRow;
    const first = await panel(t, loose, false);
    expect(screen.getByTestId('task.custom.empty')).toHaveTextContent('Choose a topic');
    expect(screen.queryByTestId('task.custom.define')).toBeNull();
    expect(screen.queryByTestId('task.labels.edit')).toBeNull();
    expect(screen.getByTestId('task.labels.manage')).toBeInTheDocument();
    first.view.unmount();

    const bare = taskRow(t, {
      state: 'idle',
      main_session_id: null,
      topic_id: '0190f000-0000-7000-8000-0000000000c9',
    }) as TaskRow;
    await panel(t, bare, false);
    expect(screen.getByTestId('task.custom.empty')).toHaveTextContent('This topic has no custom fields yet.');
    expect(screen.getByTestId('task.custom.define')).toBeInTheDocument();
  });

  it('reads no other workgroups where the organization log is not known, and survives a failed check', async () => {
    const { t } = await world({ 'f-code': 'C-1' });
    defs(t, 40, TOPIC, [CODE], STRANGER);
    const row = taskRow(t, { org_id: STRANGER, state: 'idle', main_session_id: null, topic_id: TOPIC }) as TaskRow;
    const first = await panel(t, row);
    expect(within(line('f-code')).getByTestId('task.custom.value')).toHaveTextContent('C-1');
    // no readable workgroup: nothing to check
    expect(within(line('f-code')).queryByTestId('task.custom.check')).toBeNull();
    await act(async () => undefined);
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(0);
    first.view.unmount();

    // the topic's list cannot be read (the hub refuses it): the check is incomplete – no hint, and a save says why
    const own = taskRow(t, { state: 'idle', main_session_id: null, topic_id: TOPIC }) as TaskRow;
    await panel(t, own);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    // a check that cannot read every task says the value could not be checked, and shows no hint
    act(() => fieldSet(t, 50, TASK, { 'f-code': 'C-5' }));
    await act(async () => undefined);
    expect(within(line('f-code')).getByTestId('task.custom.value')).toHaveTextContent('C-5');
    fireEvent.click(within(line('f-code')).getByTestId('task.custom.check'));
    expect(await within(line('f-code')).findByTestId('task.custom.checked')).toHaveTextContent(
      'Not every task of the topic could be read, so the value could not be checked.',
    );
    expect(hints('f-code')).toEqual([]);
    fireEvent.click(within(line('f-code')).getByTestId('task.custom.edit'));
    fireEvent.change(within(line('f-code')).getByTestId('task.custom.input'), { target: { value: 'C-3' } });
    fireEvent.click(within(line('f-code')).getByTestId('task.custom.save'));
    expect(await within(line('f-code')).findByTestId('task.custom.error')).toHaveAttribute(
      'data-code',
      'unique_unchecked',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });
});

// ADR-455 sections 2 and 3 in jsdom: the field kit (hooks, inputs, value texts and hints, label chips), "Fields of this
// topic" (FieldsDialog) and the custom fields and labels of the task page (TaskCustomFields).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { type ReactNode, useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { openEvent } from '../../src/core/crypto/event';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { createI18n, formatNumber } from '../../src/core/i18n';
import { epochKey, ORG, WG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import {
  FIELD_NAME_MAX,
  type FieldDef,
  type FieldValue,
  LABELS_PER_TASK,
  OPTIONS_MAX,
  TEXT_MAX,
  TOPIC_OPTIONS_MAX,
  VALUES_MAX,
} from '../../src/core/tasks/fields';
import { filterKey } from '../../src/core/tasks/filters';
import { loadTasks } from '../../src/core/tasks/list';
import type { Label } from '../../src/core/tasks/labels';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskCustomFields } from '../../src/ui/screens/task/TaskCustomFields';
import { CustomFieldsScreen } from '../../src/ui/screens/task/CustomFieldsScreen';
import { LabelsScreen } from '../../src/ui/screens/task/LabelsScreen';
import { TaskLabels } from '../../src/ui/screens/task/TaskLabels';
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
  mountPath,
  OTHER,
  STRANGER,
  TASK,
  ticketWorld,
  TOPIC,
  TOPIC2,
} from './ticketing-kit';
import { explained } from './explained';

const tt = (key: string, params?: Readonly<Record<string, string | number>>) =>
  params === undefined ? key : `${key} ${JSON.stringify(params)}`;

const PRIO: FieldDef = {
  id: '013e576c-e83c-79d3-8023-324353a3fc2c',
  name: 'Priority',
  type: 'single',
  options: [
    { id: '16fa8f65-ff2d-7b0f-80d4-99f76fb8979f', label: 'Low' },
    { id: 'a882be0a-8fea-7a98-8a05-67a10edd13a1', label: 'High', archived: true },
  ],
};
const AREAS: FieldDef = {
  id: 'a505fa1b-a08f-7e9d-8fc9-0644a808bff5',
  name: 'Areas',
  type: 'multi',
  options: [
    { id: 'b1e31170-7075-7362-85e2-efefb3853d62', label: 'Web' },
    { id: 'd293744b-0b08-759d-8739-6b7fc0ad36ef', label: 'Hub', archived: true },
  ],
};
const POINTS: FieldDef = {
  id: '2925be74-42cf-7111-8e3a-b94aa95c3d3d',
  name: 'Points',
  type: 'integer',
  min: 0,
  max: 10,
};
const CODE: FieldDef = { id: '41dd274d-5b62-7d04-877d-e1fe953f54b9', name: 'Code', type: 'text', unique: true };

describe('the field kit', () => {
  it('reads raw inputs, value texts and hints', () => {
    expect(rawOf(AREAS, ['b1e31170-7075-7362-85e2-efefb3853d62'])).toEqual(['b1e31170-7075-7362-85e2-efefb3853d62']);
    expect(rawOf(AREAS, 'b1e31170-7075-7362-85e2-efefb3853d62')).toEqual([]);
    expect(rawOf(POINTS, undefined)).toBe('');
    expect(rawOf(POINTS, ['x'])).toBe('');
    expect(rawOf(POINTS, 3)).toBe('3');
    expect(rawOf(PRIO, true)).toBe('true');

    expect(valueText(tt, null, true)).toBe('ticketing.bool.yes');
    expect(valueText(tt, null, false)).toBe('ticketing.bool.no');
    expect(valueText(tt, AREAS, ['b1e31170-7075-7362-85e2-efefb3853d62', 'o-z'])).toBe('Web, ticketing.option.unknown');
    expect(valueText(tt, null, ['b1e31170-7075-7362-85e2-efefb3853d62'])).toBe('ticketing.option.unknown');
    expect(valueText(tt, PRIO, 'a882be0a-8fea-7a98-8a05-67a10edd13a1')).toBe('High');
    expect(valueText(tt, CODE, 'C-1')).toBe('C-1');
    expect(valueText(tt, null, 'free')).toBe('free');
    expect(valueText(tt, PRIO, 4)).toBe('4');

    expect(valueHints(POINTS, 3)).toEqual([]);
    expect(valueHints(POINTS, 30)).toEqual(['misfit']);
    expect(valueHints({ ...PRIO, archived: true }, 'a882be0a-8fea-7a98-8a05-67a10edd13a1')).toEqual([
      'archived-field',
      'archived-option',
    ]);
    expect(valueHints(AREAS, ['b1e31170-7075-7362-85e2-efefb3853d62', 'd293744b-0b08-759d-8739-6b7fc0ad36ef'])).toEqual(
      ['archived-option'],
    );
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
    expect(valueError(tt, title, 'view_name_taken')).toBe('ticketing.views.name-taken');
    expect(valueError(tt, title, 'names_unchecked')).toBe('ticketing.names.unchecked');
    // the hub refuses a view whose range filter is not a range: the filter's own text, not a generic failure
    expect(valueError(tt, title, 'range_invalid')).toBe('ticketing.filters.range-invalid');
    expect(valueError(tt, title, 'values_too_many', undefined, 'de')).toBe(
      `ticketing.value.too-many {"max":"${formatNumber(VALUES_MAX, 'de')}"}`,
    );
    // the options of all fields of a topic together, the number in the locale's form
    expect(valueError(tt, title, 'options_too_many')).toBe(
      `ticketing.fields.options-too-many {"max":"${formatNumber(TOPIC_OPTIONS_MAX, 'en')}"}`,
    );
    expect(valueError(tt, title, 'options_too_many', undefined, 'de')).toBe(
      `ticketing.fields.options-too-many {"max":"${formatNumber(TOPIC_OPTIONS_MAX, 'de')}"}`,
    );
    // the refusals of `writeTaskFields` before anything is sent (a set the panel reads never holds them: such a newest
    // set is locked), named by their cause
    expect(valueError(tt, title, 'labels_too_many')).toBe(
      `ticketing.labels.too-many {"max":"${formatNumber(LABELS_PER_TASK, 'en')}"}`,
    );
    expect(valueError(tt, title, 'text_invalid')).toBe(
      `ticketing.value.text-invalid {"max":"${formatNumber(TEXT_MAX, 'en')}"}`,
    );
    expect(valueError(tt, title, 'forbidden')).toBe('tickets.panel.failed {"reason":"title of forbidden"}');
  });

  it('selects the labels of several organizations, the same map while nothing changed', async () => {
    const { t } = await ticketWorld();
    label(t, 10, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug', color: 'red' });
    const select = selectLabelsOf(`${t.org},${STRANGER}`);
    const first = select(t.store.getState());
    expect(first.get(t.org)!.map((item) => item.name)).toEqual(['Bug']);
    expect(first.get(STRANGER)).toEqual([]);
    expect(select(t.store.getState())).toBe(first);
    label(t, 11, '8a1cee43-6cba-7c14-889a-1883c9d886fc', { name: 'Docs' });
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
    label(t, 21, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug' });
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
    act(() =>
      fieldSet(t, 30, TASK, { '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 3 }, ['2804bad6-fe94-7a55-8f18-b2b37e300919']),
    );
    expect(screen.getByTestId('probe')).toHaveTextContent(
      '{"set":{"values":{"2925be74-42cf-7111-8e3a-b94aa95c3d3d":3},"labels":["2804bad6-fe94-7a55-8f18-b2b37e300919"]},"code":null}',
    );
  });

  it('reads the set of the task page from the hub: a newer set, a failed read, a locked set', async () => {
    const { t } = await ticketWorld();
    // the bounded workgroup pull had an older set; the hub's read of the task (`task=`) brings a newer one
    fieldSet(t, 10, TASK, { '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 1 }, ['0190f000-0000-7000-8000-0000000000e6']);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
      if (target.includes(`task=${TASK}`))
        fieldSet(t, 20, TASK, { '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2 }, ['0190f000-0000-7000-8000-0000000000e7']);
      return { events: [], next_before: null };
    });
    const row = taskRow(t, { topic_id: TOPIC }) as TaskRow;
    function Probe({ of }: { readonly of: TaskRow }) {
      return <p data-testid="probe">{JSON.stringify(useTaskFieldSet(of))}</p>;
    }
    const first = mount(t, <Probe of={row} />);
    expect(screen.getByTestId('probe')).toHaveTextContent('{"set":null,"code":null}');
    await waitFor(() =>
      expect(screen.getByTestId('probe')).toHaveTextContent(
        '{"set":{"values":{"2925be74-42cf-7111-8e3a-b94aa95c3d3d":2},"labels":["0190f000-0000-7000-8000-0000000000e7"]}',
      ),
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
    expect(screen.getAllByTestId('in.option').map((node) => node.getAttribute('data-option'))).toEqual([
      'b1e31170-7075-7362-85e2-efefb3853d62',
    ]);
    fireEvent.click(screen.getAllByTestId('in.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent('["b1e31170-7075-7362-85e2-efefb3853d62"]');
    fireEvent.click(screen.getAllByTestId('in.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent('[]');
    multi.unmount();

    const held = show(
      <Input
        def={AREAS}
        held={['d293744b-0b08-759d-8739-6b7fc0ad36ef']}
        initial={['d293744b-0b08-759d-8739-6b7fc0ad36ef']}
      />,
    );
    expect(screen.getAllByTestId('in.option')).toHaveLength(2);
    held.unmount();

    // up to 100 options: the searchable picker, ten at a time; a chosen option stays chosen while searched away
    const many: FieldDef = {
      id: '0190f000-0000-7000-8000-000000000501',
      name: 'Many',
      type: 'multi',
      options: Array.from({ length: 25 }, (_, index) => ({
        id: `0190f000-0000-7000-8000-0000000006${String(index).padStart(2, '0')}`,
        label: `Option ${String(index).padStart(2, '0')}`,
      })),
    };
    const searched = show(<Input def={many} initial={[]} />);
    expect(screen.getAllByTestId('in.option')).toHaveLength(10);
    expect(screen.getByTestId('in.picker.search')).toHaveAccessibleName('Search the options');
    fireEvent.change(screen.getByTestId('in.picker.search'), { target: { value: 'option 24' } });
    expect(screen.getAllByTestId('in.option')).toHaveLength(1);
    fireEvent.click(screen.getAllByTestId('in.option')[0]!);
    expect(screen.getByTestId('out')).toHaveTextContent('["0190f000-0000-7000-8000-000000000624"]');
    // the chosen option stays named while the search hides it
    fireEvent.change(screen.getByTestId('in.picker.search'), { target: { value: 'no such option' } });
    expect(screen.queryAllByTestId('in.option')).toHaveLength(0);
    expect(screen.getByTestId('in.picker.chosen')).toHaveTextContent('Chosen (1): Option 24');
    fireEvent.change(screen.getByTestId('in.picker.search'), { target: { value: '' } });
    expect(screen.getByTestId('out')).toHaveTextContent('["0190f000-0000-7000-8000-000000000624"]');
    searched.unmount();

    const single = show(
      <Input def={PRIO} held="a882be0a-8fea-7a98-8a05-67a10edd13a1" initial="a882be0a-8fea-7a98-8a05-67a10edd13a1" />,
    );
    expect(
      within(screen.getByTestId('in'))
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['Empty', 'Low', 'High']);
    fireEvent.change(screen.getByTestId('in'), { target: { value: '16fa8f65-ff2d-7b0f-80d4-99f76fb8979f' } });
    expect(screen.getByTestId('out')).toHaveTextContent('"16fa8f65-ff2d-7b0f-80d4-99f76fb8979f"');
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
    // no `maxLength` (UTF-16 units): 500 astral characters are a text, `valueFits` counts code points
    expect(screen.getByTestId('in')).not.toHaveAttribute('maxlength');
    expect(screen.getByTestId('in')).not.toHaveAttribute('inputmode');
    fireEvent.change(screen.getByTestId('in'), { target: { value: '𝔸'.repeat(500) } });
    expect(screen.getByTestId('in')).toHaveValue('𝔸'.repeat(500));
  });

  it('shows an option the definition does not name as "Unknown option", which can be removed', () => {
    const multi = show(
      <Input
        def={AREAS}
        held={['b1e31170-7075-7362-85e2-efefb3853d62', 'af8b6cd4-2b67-7d89-89c4-e00e01a1e2a1']}
        initial={['b1e31170-7075-7362-85e2-efefb3853d62', 'af8b6cd4-2b67-7d89-89c4-e00e01a1e2a1']}
      />,
    );
    const options = () =>
      screen
        .getAllByTestId('in.option')
        .map((node) => [node.getAttribute('data-option'), node.parentElement!.textContent]);
    expect(options()).toEqual([
      ['b1e31170-7075-7362-85e2-efefb3853d62', 'Web'],
      ['af8b6cd4-2b67-7d89-89c4-e00e01a1e2a1', 'Unknown option'],
    ]);
    fireEvent.click(screen.getAllByTestId('in.option')[1]!);
    expect(screen.getByTestId('out')).toHaveTextContent('["b1e31170-7075-7362-85e2-efefb3853d62"]');
    // removed, it is no longer offered: an unknown option is never chosen anew
    expect(options()).toEqual([['b1e31170-7075-7362-85e2-efefb3853d62', 'Web']]);
    multi.unmount();

    show(
      <Input def={PRIO} held="af8b6cd4-2b67-7d89-89c4-e00e01a1e2a1" initial="af8b6cd4-2b67-7d89-89c4-e00e01a1e2a1" />,
    );
    expect(
      within(screen.getByTestId('in'))
        .getAllByRole('option')
        .map((node) => [node.getAttribute('value'), node.textContent]),
    ).toEqual([
      ['', 'Empty'],
      ['16fa8f65-ff2d-7b0f-80d4-99f76fb8979f', 'Low'],
      ['af8b6cd4-2b67-7d89-89c4-e00e01a1e2a1', 'Unknown option'],
    ]);
    expect(screen.getByTestId('in')).toHaveValue('af8b6cd4-2b67-7d89-89c4-e00e01a1e2a1');
    fireEvent.change(screen.getByTestId('in'), { target: { value: '' } });
    expect(screen.getByTestId('out')).toHaveTextContent('""');
  });

  it('shows label chips: unknown, archived and named ones, nothing without labels', () => {
    const labels: Label[] = [
      { id: '2804bad6-fe94-7a55-8f18-b2b37e300919', name: 'Bug', color: 'red', archived: false },
      { id: '8a1cee43-6cba-7c14-889a-1883c9d886fc', name: 'Old', color: null, archived: true },
    ];
    const empty = show(<LabelChips ids={[]} labels={labels} testId="chips" />);
    expect(screen.queryByTestId('chips')).toBeNull();
    empty.unmount();
    show(
      <LabelChips
        ids={[
          '2804bad6-fe94-7a55-8f18-b2b37e300919',
          '8a1cee43-6cba-7c14-889a-1883c9d886fc',
          '10dacdcc-fe87-77dc-8064-d57442e6fa7a',
        ]}
        labels={labels}
        testId="chips"
      />,
    );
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
    // B joins: A and B are read again, one request per ref (the `ref` filter, `readRefs`)
    expect(reads()).toBe(3);
    fireEvent.click(screen.getByTestId('next'));
    await act(async () => undefined);
    expect(reads()).toBe(3);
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
      { id: '2925be74-42cf-7111-8e3a-b94aa95c3d3d', name: 'Points', type: 'integer', min: 1, max: 5 },
      PRIO,
      CODE,
      { id: '7fc9ef59-53b0-7071-8acf-b697ab7431da', name: 'Old', type: 'date', archived: true },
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
    fireEvent.change(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.name'), {
      target: { value: 'Story points' },
    });
    expect(screen.getByTestId('fields.save')).toBeEnabled();
    expect(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.min')).toHaveValue(1);
    // a text that is no integer of the one form (`1e3` is a number to the browser) is refused: the bound stays
    fireEvent.change(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.min'), {
      target: { value: '1e3' },
    });
    expect(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.min')).toHaveValue(1);
    fireEvent.change(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.min'), {
      target: { value: '' },
    });
    expect(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.min')).toHaveValue(null);
    fireEvent.change(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.max'), {
      target: { value: '8' },
    });
    expect(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.max')).toHaveValue(8);

    // unique text off and on
    const unique = within(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('fields.field.unique');
    expect(unique).toBeChecked();
    fireEvent.click(unique);
    expect(within(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('fields.field.unique')).not.toBeChecked();
    fireEvent.click(within(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('fields.field.unique'));
    expect(within(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('fields.field.unique')).toBeChecked();

    // archive and restore a field
    expect(field('7fc9ef59-53b0-7071-8acf-b697ab7431da')).toHaveAttribute('data-archived', 'true');
    expect(within(field('7fc9ef59-53b0-7071-8acf-b697ab7431da')).getByTestId('fields.field.archive')).toHaveTextContent(
      'Restore',
    );
    fireEvent.click(within(field('7fc9ef59-53b0-7071-8acf-b697ab7431da')).getByTestId('fields.field.archive'));
    expect(field('7fc9ef59-53b0-7071-8acf-b697ab7431da')).toHaveAttribute('data-archived', 'false');
    fireEvent.click(within(field('7fc9ef59-53b0-7071-8acf-b697ab7431da')).getByTestId('fields.field.archive'));
    expect(field('7fc9ef59-53b0-7071-8acf-b697ab7431da')).toHaveAttribute('data-archived', 'true');

    // options: rename, archive, restore, add
    const options = () => within(field('013e576c-e83c-79d3-8023-324353a3fc2c')).getAllByTestId('fields.option');
    fireEvent.change(within(options()[0]!).getByTestId('fields.option.label'), { target: { value: 'Lowest' } });
    expect(within(options()[0]!).getByTestId('fields.option.label')).toHaveValue('Lowest');
    expect(within(options()[0]!).getByTestId('fields.option.archive')).toHaveTextContent('Archive');
    fireEvent.click(within(options()[0]!).getByTestId('fields.option.archive'));
    expect(within(options()[0]!).getByTestId('fields.option.archive')).toHaveTextContent('Restore');
    fireEvent.click(within(options()[1]!).getByTestId('fields.option.archive'));
    expect(within(options()[1]!).getByTestId('fields.option.archive')).toHaveTextContent('Archive');
    const add = within(field('013e576c-e83c-79d3-8023-324353a3fc2c')).getByTestId('fields.option.add');
    expect(add).toBeDisabled();
    fireEvent.change(within(field('013e576c-e83c-79d3-8023-324353a3fc2c')).getByTestId('fields.option.new'), {
      target: { value: '  Mid ' },
    });
    fireEvent.click(add);
    expect(options()).toHaveLength(3);
    expect(within(options()[2]!).getByTestId('fields.option.label')).toHaveValue('Mid');
    expect(within(field('013e576c-e83c-79d3-8023-324353a3fc2c')).getByTestId('fields.option.new')).toHaveValue('');

    // a stored field keeps its type: shown, not offered
    for (const id of [
      '2925be74-42cf-7111-8e3a-b94aa95c3d3d',
      '013e576c-e83c-79d3-8023-324353a3fc2c',
      '41dd274d-5b62-7d04-877d-e1fe953f54b9',
      '7fc9ef59-53b0-7071-8acf-b697ab7431da',
    ]) {
      expect(within(field(id)).queryByTestId('fields.field.type')).toBeNull();
    }
    expect(
      within(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('fields.field.type-fixed'),
    ).toHaveTextContent('Text');

    // a new field: its type can still change - a choice another choice (options kept), an integer, a text
    expect(screen.getByTestId('fields.new.add')).toBeDisabled();
    expect(explained('fields.info')).toContain('Every task of the topic offers these fields.');
    // it explains the fields of the topic, so it is named after them and not after the field it stands beside
    expect(screen.getByTestId('fields.info')).toHaveAccessibleName(/Billing/);
    fireEvent.change(screen.getByTestId('fields.new.name'), { target: { value: ' Area ' } });
    fireEvent.change(screen.getByTestId('fields.new.type'), { target: { value: 'multi' } });
    fireEvent.click(screen.getByTestId('fields.new.add'));
    expect(screen.getAllByTestId('fields.field')).toHaveLength(5);
    expect(screen.getByTestId('fields.new.name')).toHaveValue('');
    expect(screen.getAllByTestId('fields.field.name').at(-1)).toHaveValue('Area');
    // a name counts by code points, as the contract: no `maxLength` (60 astral characters are 120 UTF-16 units)
    for (const input of [screen.getByTestId('fields.new.name'), ...screen.getAllByTestId('fields.field.name')]) {
      expect(input).not.toHaveAttribute('maxlength');
    }
    const astral = '𝔸'.repeat(FIELD_NAME_MAX);
    fireEvent.change(screen.getAllByTestId('fields.field.name').at(-1)!, { target: { value: astral } });
    expect(screen.getAllByTestId('fields.field.name').at(-1)).toHaveValue(astral);
    expect(screen.queryByTestId('fields.error')).toBeNull();
    fireEvent.change(screen.getAllByTestId('fields.field.name').at(-1)!, { target: { value: 'Area' } });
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
    fireEvent.change(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.name'), {
      target: { value: 'Points' },
    });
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

  it('shows ten of more fields and options, a new one first, and keeps an entry while it is renamed', async () => {
    const { t } = await ticketWorld();
    const many = Array.from({ length: 11 }, (_, n) => String(n + 1).padStart(12, '0'));
    const options = many.map((n) => ({ id: `0190f000-0000-7000-8001-${n}`, label: `Option ${Number(n)}` }));
    defs(t, 20, TOPIC, [
      { id: '0190f000-0000-7000-8002-000000000099', name: 'Choice', type: 'single', options },
      ...many.map((n): FieldDef => ({ id: `0190f000-0000-7000-8002-${n}`, name: `Field ${Number(n)}`, type: 'text' })),
    ]);
    mount(t, <FieldsDialog org={t.org} topic={TOPIC} topicName="Billing" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId('fields.loading')).toBeNull());
    expect(screen.getAllByTestId('fields.field')).toHaveLength(10);
    expect(screen.getAllByTestId('fields.option')).toHaveLength(10);
    fireEvent.change(screen.getByTestId('fields.option.new'), { target: { value: 'Newest' } });
    fireEvent.click(screen.getByTestId('fields.option.add'));
    expect(screen.getAllByTestId('fields.option.label')[0]).toHaveValue('Newest');
    fireEvent.change(screen.getByTestId('fields.new.name'), { target: { value: 'Added' } });
    fireEvent.click(screen.getByTestId('fields.new.add'));
    expect(screen.getAllByTestId('fields.field.name')[0]).toHaveValue('Added');
    fireEvent.change(screen.getByTestId('fields.picker.search'), { target: { value: 'field 11' } });
    fireEvent.change(screen.getByTestId('fields.field.name'), { target: { value: 'Renamed' } });
    expect(screen.getByTestId('fields.field.name')).toHaveValue('Renamed');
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
    fireEvent.change(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.name'), {
      target: { value: 'Effort' },
    });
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

  it('asks before "Close" or Escape discards unsaved changes', async () => {
    const { close } = await dialog(TOPIC);
    const name = () => within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.name');
    fireEvent.change(name(), { target: { value: 'Effort' } });
    // "Close": the question, nothing closed or discarded
    fireEvent.click(screen.getByTestId('fields.close'));
    expect(close).not.toHaveBeenCalled();
    expect(screen.getByTestId('fields.discard')).toHaveTextContent('Discard the unsaved changes of the fields?');
    fireEvent.click(screen.getByTestId('fields.discard.keep'));
    expect(screen.queryByTestId('fields.discard')).toBeNull();
    expect(name()).toHaveValue('Effort');
    // Escape asks the same
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(close).not.toHaveBeenCalled();
    expect(screen.getByTestId('fields.discard.confirm')).toHaveTextContent('Discard changes');
    fireEvent.click(screen.getByTestId('fields.discard.confirm'));
    expect(close).toHaveBeenCalledTimes(1);
  });

  it('answers the question to close with a save: no discard while it runs, its refusal shown', async () => {
    const { t, close } = await dialog(TOPIC);
    let finish: () => void = () => undefined;
    t.client.on(
      'POST /v1/events',
      () =>
        new Promise((_resolve, reject) => {
          finish = () => reject(new HubError('forbidden', 403));
        }),
    );
    fireEvent.change(within(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('fields.field.name'), {
      target: { value: 'Effort' },
    });
    fireEvent.click(screen.getByTestId('fields.close'));
    expect(screen.getByTestId('fields.discard')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('fields.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    // the question is gone while the save runs: "Discard changes" cannot close the dialog under it
    expect(screen.queryByTestId('fields.discard.confirm')).toBeNull();
    await act(async () => finish());
    expect(await screen.findByTestId('fields.error')).toHaveAttribute('data-code', 'forbidden');
    expect(close).not.toHaveBeenCalled();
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
    // every field is off: the focus is on "Close", not on the (i) that stands before it
    expect(screen.getByTestId('fields.info')).toBeEnabled();
    expect(screen.getByTestId('fields.close')).toBeEnabled();
    expect(screen.getByTestId('fields.close')).toHaveFocus();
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

  it('refuses to save more options than a topic holds together, and names the limit', async () => {
    const { t } = await ticketWorld();
    const uuid = (index: number) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`;
    // stored by another client: one option beyond the limit (the contract takes it; this client never writes it)
    const counts = [...Array.from({ length: TOPIC_OPTIONS_MAX / OPTIONS_MAX }, () => OPTIONS_MAX), 1];
    const many: FieldDef[] = counts.map((count, index) => ({
      id: uuid(0x100 + index),
      name: `Choice ${index}`,
      type: 'multi',
      options: Array.from({ length: count }, (_, item) => ({
        id: uuid(0x1000 + index * 100 + item),
        label: `O${item}`,
      })),
    }));
    defs(t, 20, TOPIC, many);
    mount(t, <FieldsDialog org={t.org} topic={TOPIC} topicName="Billing" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId('fields.loading')).toBeNull());
    fireEvent.change(screen.getAllByTestId('fields.field.name')[0]!, { target: { value: 'Renamed' } });
    fireEvent.click(screen.getByTestId('fields.save'));
    await waitFor(() => expect(screen.getByTestId('fields.error')).toHaveAttribute('data-code', 'options_too_many'));
    expect(screen.getByTestId('fields.error').textContent).toBe(
      `Nothing was saved: the fields of a topic hold at most ${formatNumber(TOPIC_OPTIONS_MAX, 'en')} options together, archived ones included. Remove options you added.`,
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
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
      'Its newest version cannot be read here – it is sealed with a key this browser does not hold, or it does not fit the format this browser knows – so it cannot be changed here.',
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
    { id: 'bba8f316-66e6-7f43-84f0-ba287b87fbd1', name: 'Due', type: 'date' },
    { id: '96b44ce9-245a-7c1d-851f-a085bc53dd6d', name: 'Done', type: 'bool' },
    { id: '7fc9ef59-53b0-7071-8acf-b697ab7431da', name: 'Old', type: 'text', archived: true },
    { id: '52c6acd2-f87d-77a4-8a00-c92486edfbda', name: 'Gone', type: 'text', archived: true },
  ];

  async function world(
    values: Record<string, unknown>,
    labels: readonly string[] = ['2804bad6-fe94-7a55-8f18-b2b37e300919', '0190f000-0000-7000-8000-0000000000e8'],
  ) {
    const { t, research } = await ticketWorld();
    defs(t, 20, TOPIC, FIELDS);
    defs(t, 21, TOPIC2, [{ id: '593cb1e2-39c4-7875-81e1-b986189f65c9', name: 'Legacy', type: 'text' }]);
    label(t, 22, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug', color: 'red' });
    label(t, 23, '8a1cee43-6cba-7c14-889a-1883c9d886fc', { name: 'Docs', color: 'blue' });
    label(t, 24, '10dacdcc-fe87-77dc-8064-d57442e6fa7a', { name: 'Old', archived: true });
    fieldSet(t, 30, TASK, values, labels);
    const row = taskRow(t, { state: 'idle', main_session_id: null, topic_id: TOPIC, number: 7 }) as TaskRow;
    const other = taskRow(t, { task_id: OTHER, state: 'idle', main_session_id: null, topic_id: TOPIC }) as TaskRow;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row, other], next_before: null }));
    return { t, research, row };
  }

  /** Mounts the panel and waits until the task's own set was read from the hub. */
  async function panel(t: TaskWorld, row: TaskRow, writer = true) {
    act(() => putTasks(t.store, [row]));
    // the custom fields of the card "About this task" and, beside them, the card "Labels" of the tab "Details"
    const mounted = mount(
      t,
      <>
        <TaskCustomFields row={row} writer={writer} />
        <TaskLabels row={row} writer={writer} />
      </>,
    );
    await waitFor(() => expect(screen.queryByTestId('task.custom.loading')).toBeNull());
    return mounted;
  }

  /** The opened body of the last sealed event the panel wrote (the workgroup's key). */
  async function lastWritten(t: TaskWorld): Promise<unknown> {
    const sealed = (t.client.of('POST /v1/events').at(-1)!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, t.world.state.epoch(WG, t.wg)))!;
    return JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
  }

  const line = (id: string) =>
    screen.getAllByTestId('task.custom.field').find((node) => node.getAttribute('data-field') === id)!;
  const hints = (id: string) =>
    within(line(id))
      .queryAllByTestId('task.custom.hint')
      .map((node) => node.getAttribute('data-hint'));

  it('shows the values with their hints, the values of other topics and the labels', async () => {
    const { t, row } = await world({
      '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 20,
      '013e576c-e83c-79d3-8023-324353a3fc2c': 'a882be0a-8fea-7a98-8a05-67a10edd13a1',
      '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1',
      '96b44ce9-245a-7c1d-851f-a085bc53dd6d': true,
      '7fc9ef59-53b0-7071-8acf-b697ab7431da': 'kept',
      '593cb1e2-39c4-7875-81e1-b986189f65c9': 'L',
      'e261ca63-7b17-7b70-8fa0-a2a515f9a476': 'Z',
    });
    fieldSet(t, 31, OTHER, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': ' c-1 ' });
    await panel(t, row);
    expect(screen.getAllByTestId('task.custom.field').map((node) => node.getAttribute('data-field'))).toEqual([
      '2925be74-42cf-7111-8e3a-b94aa95c3d3d',
      '013e576c-e83c-79d3-8023-324353a3fc2c',
      'a505fa1b-a08f-7e9d-8fc9-0644a808bff5',
      '41dd274d-5b62-7d04-877d-e1fe953f54b9',
      'bba8f316-66e6-7f43-84f0-ba287b87fbd1',
      '96b44ce9-245a-7c1d-851f-a085bc53dd6d',
      '7fc9ef59-53b0-7071-8acf-b697ab7431da',
    ]);
    expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.value')).toHaveTextContent(
      '20',
    );
    expect(hints('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).toEqual(['misfit']);
    expect(within(line('013e576c-e83c-79d3-8023-324353a3fc2c')).getByTestId('task.custom.value')).toHaveTextContent(
      'High',
    );
    expect(hints('013e576c-e83c-79d3-8023-324353a3fc2c')).toEqual(['archived-option']);
    expect(within(line('a505fa1b-a08f-7e9d-8fc9-0644a808bff5')).getByTestId('task.custom.value')).toHaveTextContent(
      '–',
    );
    expect(hints('a505fa1b-a08f-7e9d-8fc9-0644a808bff5')).toEqual([]);
    expect(within(line('96b44ce9-245a-7c1d-851f-a085bc53dd6d')).getByTestId('task.custom.value')).toHaveTextContent(
      'Yes',
    );
    expect(line('7fc9ef59-53b0-7071-8acf-b697ab7431da')).toHaveTextContent('Old (archived)');
    expect(hints('7fc9ef59-53b0-7071-8acf-b697ab7431da')).toEqual(['archived-field']);
    expect(within(line('7fc9ef59-53b0-7071-8acf-b697ab7431da')).queryByTestId('task.custom.edit')).toBeNull();
    // another task of the topic holds the unique value already (trimmed, any case): opening the page scans nothing,
    // "Check uniqueness" scans the topic on request and shows it
    const topicReads = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).filter((call) => call.target.includes(`topic=${TOPIC}`));
    await act(async () => undefined);
    expect(topicReads()).toEqual([]);
    expect(hints('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toEqual([]);
    expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).queryByTestId('task.custom.check')).toBeNull();
    const check = within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.check');
    expect(check).toHaveAccessibleName('Check uniqueness of Code');
    fireEvent.click(check);
    await waitFor(() => expect(hints('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toEqual(['duplicate']));
    expect(topicReads().length).toBeGreaterThan(0);
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).queryByTestId('task.custom.checked')).toBeNull();
    const others = screen.getAllByTestId('task.custom.other');
    expect(others.map((node) => node.textContent)).toEqual(['LegacyL', 'Unknown fieldZ']);
    expect(screen.getAllByTestId('task.labels.chips.chip').map((node) => node.textContent)).toEqual(['Bug', 'Label']);
    expect(screen.queryByTestId('task.labels.empty')).toBeNull();
  });

  it('shows ten lines in all, those of the topic first, and leads to the list page', async () => {
    const values = Object.fromEntries(
      Array.from({ length: 5 }, (_, n) => [`0190f000-0000-7000-8003-00000000000${n}`, `Value ${n}`]),
    );
    const { t, row } = await world(values);
    await panel(t, row);
    // six fields of the topic (its archived ones hold no value) and four of the five others
    expect(screen.getAllByTestId('task.custom.field')).toHaveLength(6);
    expect(screen.getAllByTestId('task.custom.other')).toHaveLength(4);
    const all = screen.getByRole('link', { name: 'Show all custom fields' });
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/fields`);
  });

  it('lists every line on the list page, searched by name and value and edited by a writer', async () => {
    const values = Object.fromEntries(
      Array.from({ length: 5 }, (_, n) => [`0190f000-0000-7000-8003-00000000000${n}`, `Value ${n}`]),
    );
    const { t, row } = await world({ ...values, [POINTS.id]: 7 });
    act(() => putTasks(t.store, [row]));
    mountPath(t, '/o/:org/t/:task/fields', <CustomFieldsScreen />, `/o/${t.org}/t/${TASK}/fields`);
    await waitFor(() => expect(screen.getByTestId('task.fields.page.rows')).toHaveAttribute('data-total', '11'));
    expect(within(line(POINTS.id)).getByTestId('task.custom.edit')).toBeEnabled();
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'value 3' } });
    await waitFor(() => expect(screen.getByTestId('task.custom.other')).toHaveTextContent('Value 3'));
    expect(screen.queryByTestId('task.custom.field')).toBeNull();
  });

  it('orders the lines of the list page by name on demand, a value of no known field last', async () => {
    const unknown = '0190f000-0000-7000-8003-000000000001';
    const { t, row } = await world({ [unknown]: 'Value', [POINTS.id]: 7 });
    act(() => putTasks(t.store, [row]));
    mountPath(t, '/o/:org/t/:task/fields', <CustomFieldsScreen />, `/o/${t.org}/t/${TASK}/fields?sort=name`);
    await waitFor(() => expect(screen.getByTestId('task.fields.page.rows')).toHaveAttribute('data-total', '7'));
    const shown = [...screen.getByTestId('task.fields.page.rows').querySelectorAll<HTMLElement>('[data-field]')];
    expect(shown.map((node) => node.dataset.field)).toEqual([
      AREAS.id,
      CODE.id,
      '96b44ce9-245a-7c1d-851f-a085bc53dd6d', // Done
      'bba8f316-66e6-7f43-84f0-ba287b87fbd1', // Due
      POINTS.id,
      PRIO.id,
      unknown,
    ]);
  });

  it('says on the list page of the custom fields why there are none', async () => {
    const { t, row } = await world({});
    const page = '/o/:org/t/:task/fields';
    const path = `/o/${t.org}/t/${TASK}/fields`;
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: null };
    });
    const says = () => screen.getByTestId('task.fields.page.empty');
    // a task without a topic: its failed read is said, then that it has none
    const loose = { ...row, topic_id: null } as TaskRow;
    act(() => putTasks(t.store, [loose]));
    const first = mountPath(t, page, <CustomFieldsScreen />, path);
    const failed = await screen.findByTestId('task.fields.page.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.fields.page.failed.retry'));
    await waitFor(() => expect(says()).toHaveTextContent('Choose a topic to use its custom fields.'));
    first.view.unmount();
    // a topic that defines no field
    const bare = { topic_id: '0190f000-0000-7000-8000-0000000000c3', updated_at: '2027-01-01T00:00:00.000Z' };
    act(() => putTasks(t.store, [{ ...row, ...bare } as TaskRow]));
    mountPath(t, page, <CustomFieldsScreen />, path);
    await waitFor(() => expect(says()).toHaveTextContent('This topic has no custom fields yet.'));
    // the newest values are sealed with a key this browser does not hold
    act(() =>
      putEvents(t.store, t.wg, [
        { ...entry(t, t.wg, 60, { kind: 'task.fields', task: TASK }, null), status: 'locked', code: 'key_missing' },
      ]),
    );
    await waitFor(() => expect(says()).toHaveTextContent('are locked'));
  });

  it('orders the labels of the list page by name on demand', async () => {
    const { t, row } = await world({}, [
      '8a1cee43-6cba-7c14-889a-1883c9d886fc',
      '2804bad6-fe94-7a55-8f18-b2b37e300919',
    ]);
    act(() => putTasks(t.store, [row]));
    mountPath(t, '/o/:org/t/:task/labels', <LabelsScreen />, `/o/${t.org}/t/${TASK}/labels?sort=name`);
    await waitFor(() =>
      expect(screen.getAllByTestId('task.label').map((node) => node.textContent)).toEqual(['Bug', 'Docs']),
    );
  });

  it('shows ten labels of a task and lists every one on the list page', async () => {
    const ids = Array.from({ length: 12 }, (_, n) => `0190f000-0000-7000-8004-0000000000${String(n).padStart(2, '0')}`);
    const { t, row } = await world({}, ids);
    ids.forEach((id, n) => label(t, 40 + n, id, { name: `Area ${n}` }));
    const shown = await panel(t, row);
    expect(screen.getAllByTestId('task.labels.chips.chip').map((node) => node.textContent)).toEqual(
      Array.from({ length: 10 }, (_, n) => `Area ${n}`),
    );
    // the labels are sealed: the link names no number
    const all = screen.getByTestId('task.labels.overview.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/labels`);
    shown.view.unmount();
    mountPath(t, '/o/:org/t/:task/labels', <LabelsScreen />, `/o/${t.org}/t/${TASK}/labels`);
    await waitFor(() => expect(screen.getByTestId('task.labels.page.rows')).toHaveAttribute('data-total', '12'));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'area 11' } });
    const names = () => screen.getAllByTestId('task.label').map((node) => node.textContent);
    await waitFor(() => expect(names()).toEqual(['Area 11']));
  });

  it('says on the list page of the labels why there are none', async () => {
    const { t, row } = await world({}, []);
    act(() => putTasks(t.store, [row]));
    const path = `/o/${t.org}/t/${TASK}/labels`;
    const first = mountPath(t, '/o/:org/t/:task/labels', <LabelsScreen />, path);
    await waitFor(() => expect(screen.getByTestId('task.labels.page.empty')).toHaveTextContent('No labels yet.'));
    first.view.unmount();
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: null };
    });
    mountPath(t, '/o/:org/t/:task/labels', <LabelsScreen />, path);
    const failed = await screen.findByTestId('task.labels.page.failed');
    fail = false;
    fireEvent.click(within(failed).getByRole('button'));
    await waitFor(() => expect(screen.getByTestId('task.labels.page.empty')).toHaveTextContent('No labels yet.'));
    act(() =>
      putEvents(t.store, t.wg, [
        { ...entry(t, t.wg, 60, { kind: 'task.fields', task: TASK }, null), status: 'locked', code: 'key_missing' },
      ]),
    );
    await waitFor(() => expect(screen.getByTestId('task.labels.page.empty')).toHaveTextContent('are locked'));
  });

  it('shows "not unique" from the tasks of the topic the browser holds, and says when a check finds none', async () => {
    const { t, row } = await world({ '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1' });
    fieldSet(t, 31, OTHER, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'c-1' });
    // the topic's list is in the store already (read by another screen): the hint shows without a scan
    await loadTasks(t.context, t.wg, filterKey({ topic: TOPIC }));
    const reads = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).length;
    await panel(t, row);
    await waitFor(() => expect(hints('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toEqual(['duplicate']));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(reads);
    // the other task's value changes: no longer held twice; the check confirms it over the whole topic
    act(() => fieldSet(t, 32, OTHER, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-2' }));
    await waitFor(() => expect(hints('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toEqual([]));
    fireEvent.click(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.check'));
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.check')).toHaveTextContent(
      'Checking …',
    );
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.check')).toHaveAccessibleName(
      'Checking …',
    );
    expect(
      await within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).findByTestId('task.custom.checked'),
    ).toHaveTextContent('No other task of the topic holds this value.');
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.check')).toHaveTextContent(
      'Check uniqueness',
    );
    // a new value: the old result no longer applies
    act(() => fieldSet(t, 33, TASK, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-7' }));
    await waitFor(() =>
      expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).queryByTestId('task.custom.checked')).toBeNull(),
    );
  });

  it('says when a check could not read every task of the topic', async () => {
    const { t, row } = await world({ '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    await panel(t, row);
    fireEvent.click(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.check'));
    expect(
      await within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).findByTestId('task.custom.checked'),
    ).toHaveTextContent('Not every task of the topic could be read, so the value could not be checked.');
    expect(hints('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toEqual([]);
  });

  it('edits a value: saves, refuses what does not fit, a duplicate and a failed write, cancels', async () => {
    const { t, row } = await world({
      '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2,
      '013e576c-e83c-79d3-8023-324353a3fc2c': 'a882be0a-8fea-7a98-8a05-67a10edd13a1',
      '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1',
    });
    fieldSet(t, 31, OTHER, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-9' });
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
    expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.edit')).toHaveAccessibleName(
      'Edit Points',
    );
    edit('2925be74-42cf-7111-8e3a-b94aa95c3d3d');
    expect(input('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).toHaveValue(2);
    fireEvent.change(input('2925be74-42cf-7111-8e3a-b94aa95c3d3d'), { target: { value: '5' } });
    save('2925be74-42cf-7111-8e3a-b94aa95c3d3d');
    await waitFor(() =>
      expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).queryByTestId('task.custom.input')).toBeNull(),
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    const LABELS = ['2804bad6-fe94-7a55-8f18-b2b37e300919', '0190f000-0000-7000-8000-0000000000e8'];
    expect(await lastWritten(t)).toEqual({
      values: {
        '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 5,
        '013e576c-e83c-79d3-8023-324353a3fc2c': 'a882be0a-8fea-7a98-8a05-67a10edd13a1',
        '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1',
      },
      labels: LABELS,
    });

    // a value out of range is refused before anything is sent; cancel leaves the form
    edit('2925be74-42cf-7111-8e3a-b94aa95c3d3d');
    fireEvent.change(input('2925be74-42cf-7111-8e3a-b94aa95c3d3d'), { target: { value: '11' } });
    // the form leaves the range to the field's own check (`noValidate`), so the click submits
    save('2925be74-42cf-7111-8e3a-b94aa95c3d3d');
    expect(
      await within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).findByTestId('task.custom.error'),
    ).toHaveAttribute('data-code', 'request_invalid');
    expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.error')).toHaveTextContent(
      'does not fit',
    );
    fireEvent.click(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.cancel'));
    expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).queryByTestId('task.custom.input')).toBeNull();
    // "Edit" again clears the error
    edit('2925be74-42cf-7111-8e3a-b94aa95c3d3d');
    expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).queryByTestId('task.custom.error')).toBeNull();
    fireEvent.click(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.cancel'));

    // the single choice keeps the archived option the task holds
    edit('013e576c-e83c-79d3-8023-324353a3fc2c');
    expect(
      within(input('013e576c-e83c-79d3-8023-324353a3fc2c'))
        .getAllByRole('option')
        .map((node) => node.getAttribute('value')),
    ).toEqual(['', '16fa8f65-ff2d-7b0f-80d4-99f76fb8979f', 'a882be0a-8fea-7a98-8a05-67a10edd13a1']);
    fireEvent.click(within(line('013e576c-e83c-79d3-8023-324353a3fc2c')).getByTestId('task.custom.cancel'));

    // a unique text another task holds is refused; a free one is written
    edit('41dd274d-5b62-7d04-877d-e1fe953f54b9');
    fireEvent.change(input('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'c-9' } });
    save('41dd274d-5b62-7d04-877d-e1fe953f54b9');
    expect(
      await within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).findByTestId('task.custom.error'),
    ).toHaveAttribute('data-code', 'duplicate');
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.error')).toHaveTextContent(
      'already',
    );
    fireEvent.change(input('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'C-2' } });
    save('41dd274d-5b62-7d04-877d-e1fe953f54b9');
    await waitFor(() =>
      expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).queryByTestId('task.custom.input')).toBeNull(),
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    // built on the task's set read again from the hub (this test's hub never stored the first write: Points is 2
    // there), only the edited value changed
    expect(await lastWritten(t)).toEqual({
      values: {
        '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2,
        '013e576c-e83c-79d3-8023-324353a3fc2c': 'a882be0a-8fea-7a98-8a05-67a10edd13a1',
        '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-2',
      },
      labels: LABELS,
    });

    // clearing a unique text needs no check; a refused write keeps the form with the reason
    refuse = true;
    edit('41dd274d-5b62-7d04-877d-e1fe953f54b9');
    fireEvent.change(input('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: '' } });
    save('41dd274d-5b62-7d04-877d-e1fe953f54b9');
    expect(
      await within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).findByTestId('task.custom.error'),
    ).toHaveAttribute('data-code', 'forbidden');
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.input')).toBeInTheDocument();
  });

  it('clears the value of an archived field, which takes no new value', async () => {
    const { t, row } = await world({
      '7fc9ef59-53b0-7071-8acf-b697ab7431da': 'kept',
      '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 3,
    });
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    expect(within(line('7fc9ef59-53b0-7071-8acf-b697ab7431da')).queryByTestId('task.custom.edit')).toBeNull();
    const clear = within(line('7fc9ef59-53b0-7071-8acf-b697ab7431da')).getByTestId('task.custom.clear');
    expect(clear).toHaveAccessibleName('Clear Old');
    fireEvent.click(clear);
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    await waitFor(() =>
      expect(within(line('7fc9ef59-53b0-7071-8acf-b697ab7431da')).getByTestId('task.custom.clear')).toBeEnabled(),
    );
    expect(within(line('7fc9ef59-53b0-7071-8acf-b697ab7431da')).queryByTestId('task.custom.error')).toBeNull();
  });

  it('shows locked values, offers no edit and refuses a write when the newest set is locked', async () => {
    const { t, row } = await world({ '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2 });
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    expect(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.value')).toHaveTextContent(
      '2',
    );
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
    const { t, row } = await world({ '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2 });
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    fireEvent.click(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.edit'));
    fireEvent.change(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.input'), {
      target: { value: '3' },
    });
    // the read before the write brings a locked newest set
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      putEvents(t.store, t.wg, [
        { ...entry(t, t.wg, 41, { kind: 'task.fields', task: TASK }, null), status: 'locked', code: 'key_missing' },
      ]);
      return { events: [], next_before: null };
    });
    fireEvent.click(within(line('2925be74-42cf-7111-8e3a-b94aa95c3d3d')).getByTestId('task.custom.save'));
    expect(await screen.findByTestId('task.custom.locked')).toBeInTheDocument();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('shows "Loading" until the set is read and names a failed read', async () => {
    const { t, row } = await world({ '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2 }, [
      '2804bad6-fe94-7a55-8f18-b2b37e300919',
    ]);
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
    const { t, row } = await world({ '7fc9ef59-53b0-7071-8acf-b697ab7431da': 'kept' });
    await panel(t, row, false);
    expect(within(line('7fc9ef59-53b0-7071-8acf-b697ab7431da')).queryByTestId('task.custom.clear')).toBeNull();
  });

  it('writes no unique text when not every task of the topic could be read', async () => {
    const { t, row } = await world({ '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    await panel(t, row);
    fireEvent.click(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.edit'));
    fireEvent.change(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.input'), {
      target: { value: 'C-2' },
    });
    fireEvent.click(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.save'));
    const error = await within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).findByTestId('task.custom.error');
    expect(error).toHaveAttribute('data-code', 'unique_unchecked');
    expect(error).toHaveTextContent('could not be checked for uniqueness. Nothing was saved');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('edits the labels, reports refusals and opens the dialogs', async () => {
    const { t, row } = await world({ '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2 }, [
      '10dacdcc-fe87-77dc-8064-d57442e6fa7a',
    ]);
    let refuse: HubError | null = new HubError('forbidden', 403);
    t.client.on('POST /v1/events', () => {
      if (refuse !== null) throw refuse;
      return accept(t.wg)();
    });
    await panel(t, row);
    expect(screen.getAllByTestId('task.labels.chips.chip').map((node) => node.textContent)).toEqual(['Old (archived)']);
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    // "Add label" opens the dialog; the card keeps its labels behind it
    expect(screen.getByTestId('task.labels.dialog')).toBeInTheDocument();
    // the dialog of the design: the task's labels with "Remove", the organization's other labels with "Add"
    const ids = (nodes: HTMLElement[]) => nodes.map((node) => node.getAttribute('data-label'));
    const current = () => screen.queryAllByTestId('task.labels.current');
    const offered = () => screen.queryAllByTestId('task.labels.offered');
    expect(ids(current())).toEqual(['10dacdcc-fe87-77dc-8064-d57442e6fa7a']);
    expect(current()[0]).toHaveTextContent('Old (archived)');
    expect(within(current()[0]!).getByTestId('task.labels.remove')).toHaveAccessibleName('Remove Old (archived)');
    expect(ids(offered())).toEqual(['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc']);
    fireEvent.click(within(offered()[0]!).getByTestId('task.labels.add'));
    fireEvent.click(within(current()[0]!).getByTestId('task.labels.remove'));
    expect(ids(current())).toEqual(['2804bad6-fe94-7a55-8f18-b2b37e300919']);
    expect(ids(offered())).toEqual(['8a1cee43-6cba-7c14-889a-1883c9d886fc']);
    // creating a label is no form of this dialog
    expect(within(screen.getByTestId('task.labels.dialog')).queryByRole('textbox', { name: 'Name' })).toBeNull();
    fireEvent.click(screen.getByTestId('task.labels.save'));
    expect(await screen.findByTestId('task.labels.error')).toHaveAttribute('data-code', 'forbidden');
    refuse = null;
    fireEvent.click(screen.getByTestId('task.labels.save'));
    await waitFor(() => expect(screen.queryByTestId('task.labels.dialog')).toBeNull());
    expect(screen.queryByTestId('task.labels.error')).toBeNull();
    // "Bug" added, the archived "Old" removed; the value of Points kept
    expect(await lastWritten(t)).toEqual({
      values: { '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 2 },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
    });
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    fireEvent.click(screen.getByTestId('task.labels.cancel'));
    expect(screen.queryByTestId('task.labels.dialog')).toBeNull();

    // "Fields of this topic" of the card "About this task" and "Manage labels" of the dialog "Labels"
    fireEvent.click(screen.getByTestId('task.custom.define'));
    expect(screen.getByTestId('fields.dialog')).toHaveTextContent('Billing');
    expect(screen.queryByTestId('task.custom.define')).toBeNull();
    fireEvent.click(screen.getByTestId('fields.close'));
    expect(screen.queryByTestId('task.labels.manage')).toBeNull();
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    fireEvent.click(screen.getByTestId('task.labels.manage'));
    expect(screen.getByTestId('labels.dialog')).toBeInTheDocument();
    expect(screen.queryByTestId('task.labels.dialog')).toBeNull();
    fireEvent.click(screen.getByTestId('labels.close'));
    expect(screen.queryByTestId('labels.dialog')).toBeNull();
  });

  it('says how many labels a task with more than ten has, and finds the others by a search to remove them', async () => {
    const id = (index: number) => `0190f000-0000-7000-8000-0000000004${String(index).padStart(2, '0')}`;
    const unknown = id(12);
    const archived = '10dacdcc-fe87-77dc-8064-d57442e6fa7a';
    const { t, row } = await world({}, [...Array.from({ length: 11 }, (_, index) => id(index)), archived, unknown]);
    for (let index = 0; index < 11; index += 1) label(t, 40 + index, id(index), { name: `Team ${index}` });
    t.client.on('POST /v1/events', accept(t.wg));
    await panel(t, row);
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    const current = () => screen.queryAllByTestId('task.labels.current').map((node) => node.dataset.label);
    const search = (value: string) =>
      fireEvent.change(screen.getByTestId('task.labels.picker.current.search'), { target: { value } });
    const remove = () => fireEvent.click(screen.getByTestId('task.labels.remove'));
    expect(current()).toHaveLength(10);
    expect(screen.getByTestId('task.labels.picker.current.more')).toHaveTextContent('Showing 10 of 13');
    search('team 10');
    expect(current()).toEqual([id(10)]);
    remove();
    // the words the rows show, also for an archived label and for one the organization's list does not name
    search('(archived)');
    expect(current()).toEqual([archived]);
    search('label');
    expect(current()).toEqual([unknown]);
    remove();
    search('');
    expect(screen.getByTestId('task.labels.picker.current.more')).toHaveTextContent('Showing 10 of 11');
    fireEvent.click(screen.getByTestId('task.labels.save'));
    await waitFor(() => expect(screen.queryByTestId('task.labels.dialog')).toBeNull());
    expect(await lastWritten(t)).toEqual({
      values: {},
      labels: [...Array.from({ length: 10 }, (_, index) => id(index)), archived],
    });
  });

  it('treats a set outside the contract (a text of several lines, 21 labels) as locked: shown, never written over', async () => {
    const many = Array.from(
      { length: 21 },
      (_, index) => `0190f000-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`,
    );
    for (const [values, labels] of [
      [{ '593cb1e2-39c4-7875-81e1-b986189f65c9': 'two\nlines' }, []],
      [{}, many],
    ] as const) {
      cleanup();
      const { t, row } = await world(values, labels);
      t.client.on('POST /v1/events', accept(t.wg));
      await panel(t, row);
      expect(screen.getByTestId('task.custom.locked')).toBeInTheDocument();
      expect(screen.queryByTestId('task.labels.edit')).toBeNull();
      expect(screen.queryByTestId('task.custom.edit')).toBeNull();
      expect(t.client.of('POST /v1/events')).toHaveLength(0);
    }
  });

  it('names a set the hub refuses as invalid as such, not as too many labels', async () => {
    const { t: u, row: other } = await world({}, []);
    u.client.on('POST /v1/events', () => {
      throw new HubError('request_invalid', 400);
    });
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
    // the organization's list of labels is the task list's ("Manage labels"), and the dialog's for a writer
    expect(screen.queryByTestId('task.labels.manage')).toBeNull();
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
    const { t } = await world({ '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1' });
    defs(t, 40, TOPIC, [CODE], STRANGER);
    const row = taskRow(t, { org_id: STRANGER, state: 'idle', main_session_id: null, topic_id: TOPIC }) as TaskRow;
    const first = await panel(t, row);
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.value')).toHaveTextContent(
      'C-1',
    );
    // no readable workgroup: nothing to check
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).queryByTestId('task.custom.check')).toBeNull();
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
    act(() => fieldSet(t, 50, TASK, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-5' }));
    await act(async () => undefined);
    expect(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.value')).toHaveTextContent(
      'C-5',
    );
    fireEvent.click(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.check'));
    expect(
      await within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).findByTestId('task.custom.checked'),
    ).toHaveTextContent('Not every task of the topic could be read, so the value could not be checked.');
    expect(hints('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toEqual([]);
    fireEvent.click(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.edit'));
    fireEvent.change(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.input'), {
      target: { value: 'C-3' },
    });
    fireEvent.click(within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).getByTestId('task.custom.save'));
    expect(
      await within(line('41dd274d-5b62-7d04-877d-e1fe953f54b9')).findByTestId('task.custom.error'),
    ).toHaveAttribute('data-code', 'unique_unchecked');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });
});

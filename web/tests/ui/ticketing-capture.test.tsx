// ADR-455 sections 2 and 3 in "Capture task" (CaptureForm.tsx) in jsdom: the topic's custom fields and the
// organization's labels once a topic is chosen, the uniqueness check before the capture, the values that do not fit,
// and the task's first `task.fields` after the capture with its failure line.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { SendError } from '../../src/core/tasks/send';

// the write of the set after the capture, replaced for one test: a text value of several lines never gets that far
// through the form (the browser keeps an input on one line, `inputValue` refuses the rest first), so its cause text is
// reached by the write's own refusal (`writeTaskFields`: `text_invalid`)
const writes = vi.hoisted(() => ({ refuse: null as string | null }));
vi.mock('../../src/core/tasks/fields', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../src/core/tasks/fields')>();
  return {
    ...actual,
    writeTaskFields: (...args: Parameters<typeof actual.writeTaskFields>) =>
      writes.refuse === null ? actual.writeTaskFields(...args) : Promise.reject(new SendError(writes.refuse)),
  };
});
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { CaptureForm } from '../../src/ui/screens/tasks/CaptureForm';
import { taskRow } from '../core/tasks/world';
import { accept, defs, fieldSet, label, mount, OTHER, ticketWorld, TOPIC, TOPIC2 } from './ticketing-kit';

async function world() {
  const { t } = await ticketWorld();
  defs(t, 20, TOPIC, [
    { id: '41dd274d-5b62-7d04-877d-e1fe953f54b9', name: 'Code', type: 'text', unique: true },
    { id: '2925be74-42cf-7111-8e3a-b94aa95c3d3d', name: 'Points', type: 'integer', min: 0, max: 10 },
    {
      id: 'a505fa1b-a08f-7e9d-8fc9-0644a808bff5',
      name: 'Areas',
      type: 'multi',
      options: [{ id: 'b1e31170-7075-7362-85e2-efefb3853d62', label: 'Web' }],
    },
    { id: '7fc9ef59-53b0-7071-8acf-b697ab7431da', name: 'Old', type: 'text', archived: true },
  ]);
  // another task of the topic holds the code "C-1"
  const other = taskRow(t, { task_id: OTHER, topic_id: TOPIC }) as TaskRow;
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [other], next_before: null }));
  fieldSet(t, 30, OTHER, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-1' });
  t.client.on('POST /v1/tasks', (body) => ({
    task: taskRow(t, { task_id: (body as { task_id: string }).task_id, topic_id: TOPIC, main_session_id: null }),
    session: null,
    events: [{ id: 'm', scope_id: t.wg, scope_seq: 1 }],
  }));
  return t;
}

const field = (id: string) =>
  within(
    screen.getAllByTestId('tickets.capture.field').find((node) => node.getAttribute('data-field') === id)!,
  ).getByTestId('tickets.capture.field.input');

describe('capture task with custom fields and labels', () => {
  it('says a check of the form before the send in its own words while an earlier request is in doubt', async () => {
    const t = await world();
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'In doubt' } });
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'C-2' } });
    const form = screen.getByTestId('tickets.capture');
    fireEvent.submit(form);
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    // the code another task holds: refused before any request goes, said as that - not as a lost answer
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'C-1' } });
    fireEvent.submit(form);
    await waitFor(() => expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'duplicate'));
    expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'false');
    expect(screen.getByTestId('tickets.capture.error')).toHaveTextContent('already holds this value');
    expect(screen.getByTestId('tickets.capture.error')).not.toHaveTextContent('may already be captured');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('shows at most ten custom fields, finds the others by their name and keeps every value', async () => {
    const t = await world();
    const id = (n: number) => `0190f000-0000-7000-8000-0000000003${String(n).padStart(2, '0')}`;
    defs(
      t,
      22,
      TOPIC,
      Array.from({ length: 12 }, (_, n) => ({ id: id(n), name: `Field ${n + 1}`, type: 'text' as const })),
    );
    t.client.on('POST /v1/events', accept(t.wg));
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    const names = () => screen.queryAllByTestId('tickets.capture.field').map((node) => node.getAttribute('data-field'));
    expect(names()).toEqual(Array.from({ length: 10 }, (_, n) => id(n)));
    expect(screen.getByTestId('tickets.capture.fields.more')).toHaveTextContent('Showing 10 of 12');
    expect(screen.queryByTestId('tickets.capture.fields.chosen')).toBeNull();
    fireEvent.change(field(id(0)), { target: { value: 'first' } });
    const search = screen.getByTestId('tickets.capture.fields.search');
    expect(search).toHaveAccessibleName('Search the fields');
    fireEvent.change(search, { target: { value: 'field 12' } });
    expect(names()).toEqual([id(11)]);
    fireEvent.change(field(id(11)), { target: { value: 'last' } });
    // a field that holds a value is named while the search hides it
    expect(screen.getByTestId('tickets.capture.fields.chosen')).toHaveTextContent('Chosen (2): Field 1, Field 12');
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Many fields' } });
    // Enter in the search sends nothing
    expect(fireEvent.keyDown(search, { key: 'Enter' })).toBe(false);
    fireEvent.change(search, { target: { value: '' } });
    expect(field(id(0))).toHaveValue('first');
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('starts the fields of another topic without the search of the one before', async () => {
    const t = await world();
    const id = (n: number) => `0190f000-0000-7000-8000-0000000004${String(n).padStart(2, '0')}`;
    const twelve = (from: number, name: string) =>
      Array.from({ length: 12 }, (_, n) => ({ id: id(from + n), name: `${name} ${n + 1}`, type: 'text' as const }));
    defs(t, 22, TOPIC, twelve(0, 'Field'));
    defs(t, 23, TOPIC2, twelve(20, 'Other'));
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    const topic = (value: string) =>
      fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value } });
    topic(TOPIC);
    fireEvent.change(screen.getByTestId('tickets.capture.fields.search'), { target: { value: 'field 12' } });
    expect(screen.getAllByTestId('tickets.capture.field')).toHaveLength(1);
    topic(TOPIC2);
    expect(screen.getByTestId('tickets.capture.fields.search')).toHaveValue('');
    expect(screen.getAllByTestId('tickets.capture.field')).toHaveLength(10);
  });

  it('checks a unique text before the capture, refuses a value that does not fit and writes the set after it', async () => {
    const t = await world();
    label(t, 21, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug', color: 'red' });
    label(t, 22, '10dacdcc-fe87-77dc-8064-d57442e6fa7a', { name: 'Old', archived: true });
    let refuse = true;
    t.client.on('POST /v1/events', () => {
      if (refuse) throw new HubError('forbidden', 403);
      return accept(t.wg)();
    });
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    // no topic: no custom fields; the labels not archived are offered
    expect(screen.queryByTestId('tickets.capture.custom')).toBeNull();
    expect(
      screen.getAllByTestId('tickets.capture.labels.option').map((node) => node.getAttribute('data-label')),
    ).toEqual(['2804bad6-fe94-7a55-8f18-b2b37e300919']);
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    expect(screen.getAllByTestId('tickets.capture.field').map((node) => node.getAttribute('data-field'))).toEqual([
      '41dd274d-5b62-7d04-877d-e1fe953f54b9',
      '2925be74-42cf-7111-8e3a-b94aa95c3d3d',
      'a505fa1b-a08f-7e9d-8fc9-0644a808bff5',
    ]);
    expect(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toHaveValue('');
    expect(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toHaveAccessibleName('Code');
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Review invoices' } });
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: ' c-1 ' } });
    fireEvent.change(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d'), { target: { value: '11' } });
    fireEvent.click(screen.getAllByTestId('tickets.capture.labels.option')[0]!);
    const form = screen.getByTestId('tickets.capture');

    // a value out of range (submitted past the browser's own range check)
    fireEvent.submit(form);
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'request_invalid');
    // the unique code another task holds
    fireEvent.change(field('2925be74-42cf-7111-8e3a-b94aa95c3d3d'), { target: { value: '3' } });
    fireEvent.submit(form);
    await waitFor(() => expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'duplicate'));
    expect(screen.getByTestId('tickets.capture.error')).toHaveTextContent('already holds this value');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(0);

    // a free code: captured, then the values and labels follow – refused here: the form keeps every value
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'C-2' } });
    fireEvent.submit(form);
    expect(await screen.findByTestId('tickets.capture.fields-error')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.getByTestId('tickets.capture.fields-error')).toHaveTextContent('could not be saved');
    expect(screen.queryByTestId('tickets.capture.done')).toBeNull();
    expect(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toHaveValue('C-2');
    expect(screen.getAllByTestId('tickets.capture.labels.option')[0]).toBeChecked();
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    // the captured task keeps its title and topic: they can no longer be changed here, the form says so; the custom
    // values and labels stay editable
    expect(screen.getByTestId('tickets.capture.captured')).toHaveTextContent('change them on its page');
    // the hint names the button as it reads now
    expect(screen.getByTestId('tickets.capture.submit')).toHaveTextContent('Save fields and labels');
    expect(screen.getByTestId('tickets.capture.captured')).toHaveTextContent('"Save fields and labels" now saves');
    expect(screen.getByTestId('tickets.capture.title')).toBeDisabled();
    expect(screen.getByTestId('tickets.capture.topic')).toBeDisabled();
    expect(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toBeEnabled();
    // saved again: the task is not captured a second time, only its values are written
    refuse = false;
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    expect(screen.queryByTestId('tickets.capture.fields-error')).toBeNull();

    // the next capture starts empty and writes its set
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.queryByTestId('tickets.capture.custom')).toBeNull();
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    expect(field('41dd274d-5b62-7d04-877d-e1fe953f54b9')).toHaveValue('');
    expect(screen.getAllByTestId('tickets.capture.labels.option')[0]).not.toBeChecked();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Second' } });
    // the multiple choice is a group named by its field (no <label> of a group)
    expect(field('a505fa1b-a08f-7e9d-8fc9-0644a808bff5')).toHaveAccessibleName('Areas');
    expect(field('a505fa1b-a08f-7e9d-8fc9-0644a808bff5')).toHaveAttribute('role', 'group');
    fireEvent.click(within(field('a505fa1b-a08f-7e9d-8fc9-0644a808bff5')).getByRole('checkbox'));
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(3));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    expect(screen.queryByTestId('tickets.capture.fields-error')).toBeNull();

    // values refused again, then given up: the task captured stays and is shown, the form closes
    refuse = true;
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Third' } });
    fireEvent.click(screen.getAllByTestId('tickets.capture.labels.option')[0]!);
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(await screen.findByTestId('tickets.capture.fields-error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument();
    expect(screen.queryByTestId('tickets.capture')).toBeNull();
    expect(t.client.of('POST /v1/tasks')).toHaveLength(3);
    // the form opened again is empty: its input belonged to the task captured
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
    expect(screen.getByTestId('tickets.capture.title')).toBeEnabled();
    expect(screen.getAllByTestId('tickets.capture.labels.option')[0]).not.toBeChecked();
    expect(screen.getByTestId('tickets.capture.submit')).toHaveTextContent('Capture task');
    expect(screen.queryByTestId('tickets.capture.captured')).toBeNull();
  });

  it('does not count the captured task as a holder of its own unique value when the values are saved again', async () => {
    const t = await world();
    let refuse = true;
    t.client.on('POST /v1/events', () => {
      if (refuse) throw new HubError('unavailable', 503);
      return accept(t.wg)();
    });
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Keyed' } });
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'C-7' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(await screen.findByTestId('tickets.capture.fields-error')).toHaveAttribute('data-code', 'unavailable');
    // the hub kept the values although the answer was lost: the captured task holds "C-7" now
    const task = (t.client.of('POST /v1/tasks')[0]!.body as { task_id: string }).task_id;
    const captured = taskRow(t, { task_id: task, topic_id: TOPIC }) as TaskRow;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [taskRow(t, { task_id: OTHER, topic_id: TOPIC }), captured],
      next_before: null,
    }));
    fieldSet(t, 31, task, { '41dd274d-5b62-7d04-877d-e1fe953f54b9': 'C-7' });
    refuse = false;
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    expect(screen.queryByTestId('tickets.capture.error')).toBeNull();
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('refuses a unique text while the workgroups to check are unknown, never captures it unchecked', async () => {
    const t = await world();
    // the organization's log is not known: whose tasks hold the code cannot be checked
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Unchecked' } });
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'C-9' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    const error = await screen.findByTestId('tickets.capture.error');
    expect(error).toHaveAttribute('data-code', 'unique_unchecked');
    expect(error).toHaveTextContent('could not be checked for uniqueness');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(0);
  });

  it('says when the hub does not support the values and labels of a task yet', async () => {
    const t = await world();
    label(t, 21, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug', color: 'red' });
    t.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 403);
    });
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Labelled' } });
    fireEvent.click(screen.getAllByTestId('tickets.capture.labels.option')[0]!);
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    const failed = await screen.findByTestId('tickets.capture.fields-error');
    expect(failed).toHaveAttribute('data-code', 'ticketing_unsupported');
    expect(failed.textContent).toBe(
      'The task was captured, but its custom fields and labels could not be saved: The hub does not support this yet.',
    );
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('names more than 20 labels as the cause when the set cannot follow the capture', async () => {
    const t = await world();
    const ids = Array.from({ length: 21 }, (_, index) => `l${String(index).padStart(2, '0')}`);
    ids.forEach((id, index) => label(t, 40 + index, id, { name: `Label ${id}` }));
    t.client.on('POST /v1/events', accept(t.wg));
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Many labels' } });
    // the picker shows ten at a time: the search finds l00 to l09, l10 to l19 and the 21st by their names
    for (const search of ['Label l0', 'Label l1', 'Label l20']) {
      fireEvent.change(screen.getByTestId('tickets.capture.labels.picker.search'), { target: { value: search } });
      for (const option of screen.getAllByTestId('tickets.capture.labels.option')) fireEvent.click(option);
    }
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    const failed = await screen.findByTestId('tickets.capture.fields-error');
    expect(failed).toHaveAttribute('data-code', 'labels_too_many');
    expect(failed.textContent).toBe(
      'The task was captured, but its custom fields and labels could not be saved: A task carries at most 20 labels.',
    );
    // captured once, nothing written
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('names a text value of several lines as the cause when the set cannot follow the capture', async () => {
    const t = await world();
    t.client.on('POST /v1/events', accept(t.wg));
    writes.refuse = 'text_invalid';
    try {
      mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
      fireEvent.click(screen.getByTestId('tickets.capture.open'));
      fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
      fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Two lines' } });
      fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'C-5' } });
      fireEvent.click(screen.getByTestId('tickets.capture.submit'));
      const failed = await screen.findByTestId('tickets.capture.fields-error');
      expect(failed).toHaveAttribute('data-code', 'text_invalid');
      expect(failed.textContent).toBe(
        'The task was captured, but its custom fields and labels could not be saved: Nothing was saved: a text value ' +
          'of this task has several lines or more than 500 characters. Correct it first.',
      );
      expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
      expect(t.client.of('POST /v1/events')).toHaveLength(0);
    } finally {
      writes.refuse = null;
    }
  });

  it('captures without a set when no value or label is given, and offers no archived label alone', async () => {
    const t = await world();
    label(t, 22, '10dacdcc-fe87-77dc-8064-d57442e6fa7a', { name: 'Old', archived: true });
    t.client.on('POST /v1/events', accept(t.wg));
    mount(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.queryByTestId('tickets.capture.labels')).toBeNull();
    expect(screen.queryByTestId('tickets.capture.labels.none')).toBeNull();
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Plain' } });
    // a value typed and emptied again is no value
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: 'X' } });
    fireEvent.change(field('41dd274d-5b62-7d04-877d-e1fe953f54b9'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // no holder was looked for: the code was empty
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(0);
  });

  it('captures without a topic in a chosen workgroup, repeats the same request after a failure and cancels', async () => {
    const { t, research } = await ticketWorld();
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return { task: taskRow(t, { task_id: (body as { task_id: string }).task_id }), session: null, events: [] };
    });
    const first = mount(t, <CaptureForm org={t.org} wgs={[]} name={() => 'None'} />);
    expect(screen.queryByTestId('tickets.capture.open')).toBeNull();
    first.view.unmount();

    mount(t, <CaptureForm org={t.org} wgs={[t.wg, research]} name={(wg) => (wg === t.wg ? 'Default' : 'Research')} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.getByTestId('tickets.capture.wg')).toHaveValue(t.wg);
    fireEvent.change(screen.getByTestId('tickets.capture.wg'), { target: { value: research } });
    expect(screen.getByTestId('tickets.capture.wg')).toHaveValue(research);
    fireEvent.change(screen.getByTestId('tickets.capture.wg'), { target: { value: t.wg } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'No topic' } });
    fireEvent.change(screen.getByTestId('tickets.capture.person'), { target: { value: t.me.id } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'unavailable');
    // the answer was lost: the error line says that the task may exist already
    expect(screen.getByTestId('tickets.capture.error').textContent).toBe(
      'The answer was lost; the task may already be captured: Service unavailable',
    );
    fail = false;
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    const [before, after] = t.client.of('POST /v1/tasks');
    expect(after!.body).toBe(before!.body);
    expect(before!.body).toMatchObject({ wg_id: t.wg, assignee_id: t.me.id });
    expect((before!.body as { topic_id?: string | null }).topic_id ?? null).toBeNull();
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.queryByTestId('tickets.capture')).toBeNull();
  });
});

// The head and the fields panel of a task page where the hub or the address brings something out of the usual way: a
// linked pull request whose details do not open is left out of the head's sub-line, and "Edit fields" asked for by the
// address while the form is open keeps what was typed.
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { loadLinks } from '../../src/core/pulls/links';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { TaskFields } from '../../src/ui/screens/task/TaskFields';
import { TaskSubLine } from '../../src/ui/screens/task/TaskHeadLine';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';

describe('the sub-line of the head without the task at a glance', () => {
  it('names the linked pull requests it can open and leaves out one without details', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { number: 42 }) as TaskRow;
    const opened = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    // a link of an older hub carries no sealed body: the browser knows no number of it
    const legacy = { ...(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 8 } })), sealed: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [legacy, opened], next_cursor: null }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    mount(t, [{ path: '/', element: <TaskSubLine row={row} workgroup="Research" glance={null} /> }], '/');
    expect(screen.getAllByTestId('task.subline.pull').map((pull) => pull.textContent)).toEqual(['#7']);
    expect(screen.getByTestId('task.subline')).toHaveTextContent(/^#42·Research·#7$/);
    expect(screen.queryByTestId('task.subline.none')).toBeNull();
  });
});

describe('"Edit fields" of the address', () => {
  it('opens the form once, and keeps what was typed when it is asked for again', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { number: 42 }) as TaskRow;
    const element = <TaskFields row={row} writer directory={EMPTY_DIRECTORY} />;
    const { router } = mount(t, [{ path: '/t', element }], '/t?tab=details&open=fields');
    const title = await screen.findByTestId('task.fields.form.title');
    await waitFor(() => expect(router.state.location.search).toBe('?tab=details'));
    fireEvent.change(title, { target: { value: 'Review all invoices' } });
    await act(() => router.navigate('/t?tab=details&open=fields'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=details'));
    expect(screen.getByTestId('task.fields.form.title')).toHaveValue('Review all invoices');
  });
});

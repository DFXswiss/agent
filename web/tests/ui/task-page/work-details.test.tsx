// The tab "Details" in two columns (`screens/task/work/WorkDetails.tsx`, WM-08): the workgroup among the facts by its
// name, and in words while its name is not known - never its ID.
import { cleanup, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { type Directory, EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { WorkDetails } from '../../../src/ui/screens/task/work/WorkDetails';
import { mountWork, workWorld } from '../work/world';
import { stored } from './kit';

afterEach(cleanup);

describe('the workgroup of a task in two columns', () => {
  it('is its name, and "Workgroup without a name" while no name of it was read', async () => {
    const t = await workWorld();
    const row = stored(t);
    const details = (directory: Directory) => (
      <WorkDetails
        row={row}
        writer={false}
        directory={directory}
        fields={(after, facts) => (
          <>
            {facts}
            {after}
          </>
        )}
        summary={null}
        rest={null}
      />
    );
    const view = mountWork(t, details(EMPTY_DIRECTORY));
    expect(screen.getByTestId('task.detail.workgroup')).toHaveTextContent('Workgroup without a name');
    expect(screen.getByTestId('task.detail.workgroup')).not.toHaveTextContent(t.wg);
    view.update(details({ ...EMPTY_DIRECTORY, workgroups: new Map([[t.wg, 'Research']]) }));
    expect(screen.getByTestId('task.detail.workgroup')).toHaveTextContent('Research');
  });
});

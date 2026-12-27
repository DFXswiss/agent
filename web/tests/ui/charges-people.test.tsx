// The consumption per person on the costs tab of a task before anyone used something (`src/ui/task-tabs/people.tsx`);
// the people with their amounts: `shared-session.test.tsx`.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ChargesTab } from '../../src/ui/task-tabs/charges/ChargesTab';
import { totals } from '../core/billing/world';
import { taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';

describe('consumption per person', () => {
  it('says that nobody used anything yet while the hub names no person', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({
      sessions: [{ session_id: MAIN, ...totals }],
      total_micro_usd: 448_200,
      people: [],
    }));
    mount(t, [{ path: '/', element: <ChargesTab orgId={t.org} taskId={TASK} /> }], '/');
    expect(await screen.findByTestId('charges.people.empty')).toHaveTextContent('No usage yet.');
    expect(screen.queryByTestId('charges.people')).toBeNull();
  });
});

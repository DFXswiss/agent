// The form of a new milestone for a person who may create none anywhere (ADR-1049 section 5): the page says so instead
// of a form. The verified log of the test world always lets a member write its default workgroup, so the rights are
// replaced here by a state without any scope.
import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { milestoneWorld, open } from './milestones-kit';

vi.mock('../../src/core/milestones/rights', async (original) => ({
  ...(await original<typeof import('../../src/core/milestones/rights')>()),
  creatableScopes: () => [],
}));

describe('a new milestone without any scope', () => {
  it('says who creates milestones instead of showing the form', async () => {
    const t = await milestoneWorld();
    open(t, `/o/${t.org}/milestones/new`);
    expect(await screen.findByTestId('milestone.new.none')).toHaveTextContent('You may create no milestone here');
    expect(screen.queryByTestId('milestone.new.form')).toBeNull();
  });
});

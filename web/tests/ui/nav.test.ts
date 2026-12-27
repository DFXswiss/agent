// The category of a page in the navigation (`src/ui/nav.ts`); the pages below a category: `shell/design.test.tsx`.
import { describe, expect, it } from 'vitest';
import { currentCategory } from '../../src/ui/nav';

describe('the category of a page', () => {
  it('is none for a page whose category the menu does not know', () => {
    const page = { id: 'plans', order: 1, to: '/o/:org/plans', labelKey: 'shell.page.tasks', category: 'example' };
    expect(currentCategory([page], '/o/o1/plans')).toBeNull();
    // the same page in a category the menu knows
    expect(currentCategory([{ ...page, category: 'work' }], '/o/o1/plans')?.category.id).toBe('work');
  });
});

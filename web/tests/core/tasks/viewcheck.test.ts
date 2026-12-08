// ADR-455 section 6: the contract of a saved view's body (`body_view_profile`, `view_filters`), the twin of the agent
// tool's `viewcheck.body_problem` – the first key a body breaks, null when it fits whole.
import { describe, expect, it } from 'vitest';
import { isViewColumn, viewBodyProblem } from '../../../src/core/tasks/viewcheck';

const F = '3f524cdc-07a1-71d7-8c62-20bdb049fe8d';
const O = '2352da72-80f1-7dec-8c3a-cf1ba84eb945';
const L = '2804bad6-fe94-7a55-8f18-b2b37e300919';

const BASE = {
  name: 'Mine',
  shared: false,
  mode: 'table',
  filters: {},
  columns: ['number', 'title', `field:${F}`],
  sort: { column: 'number', direction: 'desc' },
};

const problem = (extra: Record<string, unknown>) => viewBodyProblem({ ...BASE, ...extra });
const filterProblem = (filters: Record<string, unknown>) => problem({ filters });

describe('the body of a saved view', () => {
  it('accepts a body with every key of the contract', () => {
    expect(viewBodyProblem(BASE)).toBeNull();
    expect(
      problem({
        widths: { title: 300, [`field:${F}`]: 20 },
        titles: { title: 'Subject' },
        deleted: false,
        group_by: `field:${F}`,
        collapsed: ['todo', 'none', O],
        filters: {
          orgs: [O],
          workgroups: [O],
          labels: [L],
          state: 'idle',
          overview: 'waiting',
          status: 'todo',
          urgency: 'high',
          assignee: 'none',
          topic: O,
          github_org: 'DFXswiss',
          github_repo: 'DFXswiss/agent',
          fields: { [F]: { min: -1, max: 5 }, [O]: { from: '2026-01-01', to: '2026-12-31' } },
          mine: true,
          search: 'invoice',
          title: 'Bill',
          not_unique: true,
          number: { min: 1, max: 9 },
          created: { from: '2026-01-01' },
          activity: { to: '2026-02-01' },
        },
      }),
    ).toBeNull();
    for (const rule of [{ options: [O] }, { bool: 'empty' }, { text: 'x' }]) {
      expect(filterProblem({ fields: { [F]: rule } })).toBeNull();
    }
    expect(problem({ group_by: 'labels' })).toBeNull();
  });

  it('names a body that is no object and the first required key missing', () => {
    expect(viewBodyProblem(null)).toBe('body');
    expect(viewBodyProblem([])).toBe('body');
    const { sort: _sort, ...unsorted } = BASE;
    expect(viewBodyProblem(unsorted)).toBe('sort');
  });

  it('names the first key the contract refuses', () => {
    expect(problem({ extra: 1 })).toBe('extra');
    expect(problem({ name: '' })).toBe('name');
    expect(problem({ name: 'a\nb' })).toBe('name');
    expect(problem({ name: 'x'.repeat(101) })).toBe('name');
    expect(problem({ shared: 'yes' })).toBe('shared');
    expect(problem({ mode: 'board' })).toBeNull();
    expect(problem({ mode: 'kanban' })).toBe('mode');
    expect(problem({ columns: 'title' })).toBe('columns');
    expect(problem({ columns: ['title', 'title'] })).toBe('columns');
    expect(problem({ columns: ['field:f1'] })).toBe('columns');
    expect(problem({ columns: Array.from({ length: 101 }, () => 'title') })).toBe('columns');
    expect(problem({ sort: { column: 'title' } })).toBe('sort');
    expect(problem({ sort: { column: 'title', direction: 'up' } })).toBe('sort');
    expect(problem({ sort: { column: 'nope', direction: 'asc' } })).toBe('sort');
    expect(problem({ sort: null })).toBe('sort');
    expect(problem({ widths: { title: 19 } })).toBe('widths');
    expect(problem({ widths: { title: 2001 } })).toBe('widths');
    expect(problem({ widths: { title: 20.5 } })).toBe('widths');
    expect(problem({ widths: { nope: 100 } })).toBe('widths');
    expect(problem({ widths: [] })).toBe('widths');
    expect(problem({ titles: { title: 'x'.repeat(61) } })).toBe('titles');
    expect(problem({ deleted: 1 })).toBe('deleted');
    expect(problem({ group_by: 'title' })).toBe('group_by');
    expect(problem({ group_by: 'field:f1' })).toBe('group_by');
    expect(problem({ group_by: 3 })).toBe('group_by');
    expect(problem({ collapsed: 'todo' })).toBe('collapsed');
    expect(problem({ collapsed: ['someday'] })).toBe('collapsed');
    expect(problem({ collapsed: Array.from({ length: 201 }, () => 'todo') })).toBe('collapsed');
  });

  it('names the first filter the contract refuses', () => {
    expect(problem({ filters: [] })).toBe('filters');
    expect(problem({ filters: null })).toBe('filters');
    expect(filterProblem({ colour: 'red' })).toBe('filters.colour');
    expect(filterProblem({ orgs: ['o1'] })).toBe('filters.orgs');
    expect(filterProblem({ workgroups: Array.from({ length: 101 }, () => O) })).toBe('filters.workgroups');
    expect(filterProblem({ labels: Array.from({ length: 21 }, () => L) })).toBe('filters.labels');
    expect(filterProblem({ state: 'sleeping' })).toBe('filters.state');
    expect(filterProblem({ overview: 'all' })).toBe('filters.overview');
    expect(filterProblem({ status: 'open' })).toBe('filters.status');
    expect(filterProblem({ urgency: 'asap' })).toBe('filters.urgency');
    expect(filterProblem({ assignee: 'nobody' })).toBe('filters.assignee');
    expect(filterProblem({ topic: 7 })).toBe('filters.topic');
    expect(filterProblem({ github_org: 'a b' })).toBe('filters.github_org');
    expect(filterProblem({ github_repo: 5 })).toBe('filters.github_repo');
    expect(filterProblem({ mine: 'yes' })).toBe('filters.mine');
    expect(filterProblem({ search: '' })).toBe('filters.search');
    expect(filterProblem({ title: 'x'.repeat(201) })).toBe('filters.title');
    expect(filterProblem({ not_unique: false })).toBe('filters.not_unique');
    expect(filterProblem({ number: { min: 0 } })).toBe('filters.number');
    expect(filterProblem({ number: {} })).toBe('filters.number');
    expect(filterProblem({ number: { min: 1.5 } })).toBe('filters.number');
    expect(filterProblem({ created: { from: '2026-13-01' } })).toBe('filters.created');
    expect(filterProblem({ activity: { since: '2026-01-01' } })).toBe('filters.activity');
    // the custom field filters: field IDs, at most 20, each a rule of the contract
    expect(filterProblem({ fields: [] })).toBe('filters.fields');
    expect(filterProblem({ fields: { f1: { min: 1 } } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: {} } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: 'x' } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: { options: [] } } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: { options: ['o1'] } } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: { bool: 'maybe' } } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: { text: 'a\nb' } } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: { min: Number.MAX_SAFE_INTEGER + 2 } } })).toBe('filters.fields');
    expect(filterProblem({ fields: { [F]: { between: 1 } } })).toBe('filters.fields');
    const many = (count: number) =>
      Object.fromEntries(
        Array.from({ length: count }, (_, index) => [
          `0190f000-0000-7000-8000-0000000004${String(index).padStart(2, '0')}`,
          { min: 1 },
        ]),
      );
    expect(filterProblem({ fields: many(21) })).toBe('filters.fields');
    expect(filterProblem({ fields: many(20) })).toBeNull();
  });

  it('knows the column keys of the contract', () => {
    expect(isViewColumn('workgroup')).toBe(true);
    expect(isViewColumn(`field:${F}`)).toBe(true);
    expect(isViewColumn('field:')).toBe(false);
    expect(isViewColumn('owner')).toBe(false);
    expect(isViewColumn(1)).toBe(false);
  });
});

describe('limits beyond U+FFFF', () => {
  it('counts code points in the name (100), a column title (60) and the search (200)', () => {
    const smile = '\u{1F600}';
    expect(problem({ name: smile.repeat(100) })).toBeNull();
    expect(problem({ name: smile.repeat(101) })).toBe('name');
    expect(problem({ titles: { title: smile.repeat(60) } })).toBeNull();
    expect(problem({ titles: { title: smile.repeat(61) } })).toBe('titles');
    expect(filterProblem({ search: smile.repeat(200) })).toBeNull();
    expect(filterProblem({ search: smile.repeat(201) })).toBe('filters.search');
  });
});

describe('field filters at their bounds', () => {
  const uuid = (index: number) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`;
  const options = (count: number) => Array.from({ length: count }, (_, index) => uuid(0x100 + index));
  const fields = (count: number, rule: Record<string, unknown>) =>
    Object.fromEntries(Array.from({ length: count }, (_, index) => [uuid(index), rule]));

  it('takes 20 field filters of 50 options and 200 characters, and refuses one more of each', () => {
    expect(filterProblem({ fields: fields(20, { options: options(50), text: 'x'.repeat(200) }) })).toBeNull();
    expect(filterProblem({ fields: fields(21, { bool: 'yes' }) })).toBe('filters.fields');
    expect(filterProblem({ fields: fields(1, { options: options(51) }) })).toBe('filters.fields');
    expect(filterProblem({ fields: fields(1, { text: 'x'.repeat(201) }) })).toBe('filters.fields');
  });
});

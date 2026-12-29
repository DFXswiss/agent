// U-WEB-chat-claude (ADR-105 addendum of 2026-12-02): the pure part of Claude Code's look – the head and result of a
// tool call as Claude Code 2.1.330 writes them (a result kept as a line count since 2026-12-12), the runs of tool calls
// its normal view folds into one line with their summary, the end of a turn, model names and durations.
import { describe, expect, it } from 'vitest';
import {
  deliveredOrder,
  diffRows,
  duration,
  editedFiles,
  groupTools,
  INTERRUPTED,
  mcpTool,
  labelledModel,
  modelName,
  parseInput,
  resultLines,
  RUN_MAX,
  shortPath,
  textLines,
  TOOL_GROUP,
  type ToolGroupBody,
  toolHead,
  toolResult,
  toolSummary,
  TURN,
  turns,
  turnSince,
  withoutFileCalls,
} from '../../../src/core/chat/claude';
import { FILE_GROUP, groupFiles } from '../../../src/core/chat/files';
import type { TimelineItem } from '../../../src/core/chat/timeline';

let seq = 0;
const WORK = '/srv/sessions/0190f000-0000-7000-8000-0000000000a1/work';

function item(kind: string, overrides: Partial<TimelineItem> = {}): TimelineItem {
  seq += 1;
  return {
    key: `e${seq}`,
    kind,
    source: 'event',
    at: 1000 * seq,
    seq,
    sessionId: 'main',
    author: 'u1',
    body: {},
    code: null,
    subagent: null,
    ...overrides,
  };
}

const call = (name: string, failed = false, overrides: Partial<TimelineItem> = {}) =>
  item('session.tool', { body: { name, is_error: failed }, ...overrides });

describe('tool heads', () => {
  it('names a tool as Claude Code does and shows its arguments', () => {
    expect(toolHead('Read', JSON.stringify({ file_path: `${WORK}/src/app.py` }), '')).toEqual({
      name: 'Read',
      args: 'src/app.py',
    });
    expect(toolHead('Edit', JSON.stringify({ file_path: '/etc/hosts', old_string: 'a' }), '')).toEqual({
      name: 'Update',
      args: '/etc/hosts',
    });
    expect(toolHead('Bash', JSON.stringify({ command: 'npm test\nnpm run lint' }), '').args).toBe('npm test…');
    expect(toolHead('Grep', JSON.stringify({ pattern: 'secret', path: `${WORK}/src`, '-n': true }), '')).toEqual({
      name: 'Search',
      args: 'pattern: "secret", path: "src", -n: true',
    });
    expect(toolHead('Glob', JSON.stringify({ pattern: '**/*.py' }), '').name).toBe('Search');
    expect(
      toolHead('mcp__platform__get_operation', JSON.stringify({ operation_id: 'op', wait_seconds: 30 }), ''),
    ).toEqual({
      name: 'platform - get_operation (MCP)',
      args: 'operation_id: "op", wait_seconds: 30',
    });
    // an MCP tool never takes a bare argument; an unknown tool shows its name
    expect(toolHead('mcp__my_server__Read', JSON.stringify({ file_path: 'x' }), '').args).toBe('file_path: "x"');
    expect(toolHead('Thing', '{}', '')).toEqual({ name: 'Thing', args: '' });
    // a bare key that is not a string, an input that is cut or no object: the summary stands in
    expect(toolHead('Read', JSON.stringify({ file_path: 3 }), '').args).toBe('file_path: 3');
    expect(toolHead('Read', '{"file_path": "/srv/sessions/x/wo', `${WORK}/a.py`)).toEqual({
      name: 'Read',
      args: 'a.py',
    });
    expect(toolHead('Read', '[1]', 'x').args).toBe('x');
    expect(toolHead('Read', 'null', 'x').args).toBe('x');
  });

  it('splits MCP names, parses inputs and shortens paths of the working directory only', () => {
    expect(mcpTool('mcp__platform__dfx_debug')).toEqual({ server: 'platform', tool: 'dfx_debug' });
    expect(mcpTool('mcp__my_server__tool')).toEqual({ server: 'my_server', tool: 'tool' });
    expect(mcpTool('Read')).toBeNull();
    expect(parseInput('{"a":1}')).toEqual({ a: 1 });
    expect(parseInput('not json')).toBeNull();
    expect(shortPath(`${WORK}/a/b.ts`)).toBe('a/b.ts');
    expect(shortPath(WORK)).toBe(WORK);
    expect(shortPath('/tmp/x')).toBe('/tmp/x');
  });
});

describe('tool results', () => {
  it('summarises the reading tools and keeps the output of the others', () => {
    expect(toolResult('Read', '     1\tone\n     2\ttwo\n', false)).toEqual({
      summary: { key: 'read', count: 2 },
      lines: [],
      error: false,
      interrupted: false,
    });
    expect(toolResult('Glob', 'a.py\nb.py', false)).toMatchObject({
      summary: { key: 'files', count: 2 },
      lines: ['a.py', 'b.py'],
    });
    expect(toolResult('Glob', 'No files found', false)).toMatchObject({ summary: null, lines: ['No files found'] });
    expect(toolResult('Grep', 'Found 2 files\na\nb', false)).toMatchObject({
      summary: null,
      lines: ['Found 2 files', 'a', 'b'],
    });
    expect(toolResult('Grep', 'a.py:1:x', false)).toMatchObject({
      summary: { key: 'lines', count: 1 },
      lines: ['a.py:1:x'],
    });
    expect(toolResult('Grep', '', false)).toMatchObject({ summary: { key: 'empty', count: 0 }, lines: [] });
    expect(toolResult('Bash', 'out\n', false)).toMatchObject({ summary: null, lines: ['out'] });
    expect(toolResult('Bash', '  \n', false)).toMatchObject({ summary: { key: 'empty', count: 0 } });
    // a successful edit shows nothing below its head: its result is the tool's raw response
    expect(toolResult('Edit', '{"filePath":"app.py","oldString":"a"}', false)).toEqual({
      summary: null,
      lines: [],
      error: false,
      interrupted: false,
    });
  });

  it('marks failures and calls that ended without a result', () => {
    expect(toolResult('Bash', 'Exit code 1\nno such file', true)).toEqual({
      summary: null,
      lines: ['Exit code 1', 'no such file'],
      error: true,
      interrupted: false,
    });
    expect(toolResult('Bash', '', true)).toMatchObject({ lines: [''], error: true });
    expect(toolResult('Bash', INTERRUPTED, true)).toMatchObject({ interrupted: true, error: true });
    expect(textLines('a\nb\n\n')).toEqual(['a', 'b']);
    expect(textLines('')).toEqual([]);
  });
});

describe('diffs of events stored with a patch (before 2026-12-12)', () => {
  it('numbers the rows of a unified diff and counts its lines', () => {
    const patch = [
      '--- a/app.py',
      '+++ b/app.py',
      '@@ -1,3 +1,3 @@',
      ' def add(a, b):',
      '-    return a - b',
      '+    return a + b',
      '\\ No newline at end of file',
      '@@ -10,2 +10,3 @@',
      ' x',
      '+y',
      '+z',
      '-w',
      '',
    ].join('\n');
    expect(diffRows(patch)).toEqual({
      rows: [
        { kind: 'context', number: 1, text: 'def add(a, b):' },
        { kind: 'remove', number: 2, text: '    return a - b' },
        { kind: 'add', number: 2, text: '    return a + b' },
        { kind: 'gap', number: null, text: '...' },
        { kind: 'context', number: 10, text: 'x' },
        { kind: 'add', number: 11, text: 'y' },
        { kind: 'add', number: 12, text: 'z' },
        { kind: 'remove', number: 11, text: 'w' },
      ],
      added: 3,
      removed: 2,
    });
    expect(diffRows('@@ -0,0 +1 @@\n+only')).toEqual({
      rows: [{ kind: 'add', number: 1, text: 'only' }],
      added: 1,
      removed: 0,
    });
    expect(diffRows('')).toEqual({ rows: [], added: 0, removed: 0 });
  });
});

describe('results kept as a line count (owner decision of 2026-12-12)', () => {
  it('summarises the count of a result whose text is not kept', () => {
    expect(toolResult('Read', '', false, 12)).toEqual({
      summary: { key: 'read', count: 12 },
      lines: [],
      error: false,
      interrupted: false,
    });
    for (const name of ['Glob', 'Grep', 'Bash', 'mcp__platform__get_task'])
      expect(toolResult(name, '', false, 3)).toEqual({
        summary: { key: 'output', count: 3 },
        lines: [],
        error: false,
        interrupted: false,
      });
    expect(toolResult('Bash', '', false, 0)).toMatchObject({ summary: { key: 'empty', count: 0 }, lines: [] });
    expect(toolResult('Edit', '', false, 4)).toMatchObject({ summary: null, lines: [] });
    // a failure keeps its first line, whatever the count
    expect(toolResult('Bash', 'Exit code 1', true, 40)).toMatchObject({ lines: ['Exit code 1'], error: true });
  });

  it('reads the count of an event, and none of an older event or an invalid value', () => {
    expect(resultLines({ result_lines: 7 })).toBe(7);
    expect(resultLines({ result_lines: 0 })).toBe(0);
    expect(resultLines({ result_summary: 'old text' })).toBeNull();
    expect(resultLines({ result_lines: -1 })).toBeNull();
    expect(resultLines({ result_lines: 1.5 })).toBeNull();
    expect(resultLines({ result_lines: '7' })).toBeNull();
    expect(resultLines(null)).toBeNull();
  });
});

describe('runs of tool calls', () => {
  it('folds the tool calls and hook decisions of one session into one group', () => {
    const prompt = item('prompt', { sessionId: null });
    const read = call('Read');
    const hook = item('session.hook', { body: { decision: 'deny' } });
    const grep = call('Grep', true);
    const output = item('session.output');
    const edit = call('Edit', true);
    const bash = call('Bash');
    const child = call('Read', false, { sessionId: 'child' });
    const lone = item('session.hook');
    const malformed = item('session.tool', { body: null });
    const grouped = groupTools([prompt, read, hook, grep, output, edit, bash, child, output, lone, malformed]);
    expect(grouped.map((row) => [row.kind, row.key])).toEqual([
      ['prompt', prompt.key],
      [TOOL_GROUP, `t${read.key}`],
      ['session.output', output.key],
      ['session.tool', edit.key],
      [TOOL_GROUP, `t${bash.key}`],
      [TOOL_GROUP, `t${child.key}`],
      ['session.output', output.key],
      ['session.hook', lone.key],
      ['session.tool', malformed.key],
    ]);
    expect((grouped[1]!.body as ToolGroupBody).items).toEqual([read, hook, grep]);
    // hook decisions without a tool call stay items of their own
    expect(groupTools([hook, lone])).toEqual([hook, lone]);
    expect(groupTools([])).toEqual([]);
  });

  it('draws every tool Claude Code does not fold on its own and splits a long run', () => {
    const agent = call('Agent');
    const todo = call('TodoWrite');
    const fetch = call('WebFetch');
    const mcp = call('mcp__platform__get_operation');
    const grouped = groupTools([call('Read'), agent, todo, mcp, fetch]);
    expect(grouped.map((row) => row.kind)).toEqual([
      TOOL_GROUP,
      'session.tool',
      'session.tool',
      TOOL_GROUP,
      'session.tool',
    ]);
    expect(grouped[1]).toBe(agent);
    expect(grouped[2]).toBe(todo);
    expect(grouped[4]).toBe(fetch);
    // a run longer than RUN_MAX continues in the next group
    const reads = Array.from({ length: RUN_MAX + 1 }, () => call('Read'));
    const split = groupTools(reads);
    expect(split.map((row) => (row.body as ToolGroupBody).items.length)).toEqual([RUN_MAX, 1]);
    expect(split[1]!.key).toBe(`t${reads[RUN_MAX]!.key}`);
  });

  it('summarises a run in Claude Code order with the number of failures', () => {
    const run = [
      call('mcp__platform__get_operation'),
      call('Bash', true),
      call('Glob'),
      call('mcp__platform__workvm_exec', true),
      call('Read'),
      call('Grep'),
      call('WebSearch'),
      call('mcp__github__get'),
      item('session.hook'),
      call('Edit'),
      item('session.tool', { body: 'x' }),
    ];
    // only the folded calls count: WebSearch, the edit and the malformed call are drawn on their own
    expect(toolSummary(run)).toEqual({
      parts: [
        { verb: 'read', target: null, count: 1 },
        { verb: 'searched', target: null, count: 2 },
        { verb: 'called', target: 'platform', count: 2 },
        { verb: 'called', target: 'github', count: 1 },
        { verb: 'ran', target: null, count: 1 },
      ],
      failed: 2,
    });
  });
});

describe('edits drawn once', () => {
  const edit = (name: string, input: unknown, overrides: Partial<TimelineItem> = {}) =>
    item('session.tool', { body: { name, is_error: false, input: JSON.stringify(input) }, ...overrides });
  const file = (body: unknown, overrides: Partial<TimelineItem> = {}) => item('session.file', { body, ...overrides });

  it('leaves out a successful edit call whose change is a file item of the same session', () => {
    const write = edit('Write', { file_path: `${WORK}/notes.md` });
    const update = edit('Edit', { file_path: './app.py' });
    const notebook = edit('NotebookEdit', { notebook_path: 'nb/a.ipynb' });
    const unbound = edit('Edit', { file_path: 'x.py' }, { sessionId: null });
    const files = [
      file({ path: 'notes.md', op: 'write' }),
      file({ path: 'app.py', op: 'edit' }),
      file({ path: 'nb', op: 'edit', paths: ['nb/a.ipynb', 7] }),
      file({ path: 'x.py' }, { sessionId: null }),
      file({ paths: ['ignored'] }),
      file(null),
    ];
    // the guest journals each call's file item right after it
    const items = [write, files[0]!, update, files[1]!, notebook, files[2]!, unbound, ...files.slice(3)];
    expect(withoutFileCalls(items)).toEqual(files);
  });

  it('keeps every other tool call', () => {
    const failed = item('session.tool', { body: { name: 'Edit', is_error: true, input: '{"file_path":"app.py"}' } });
    const outside = edit('Write', { file_path: '/tmp/scratch.txt' });
    const child = edit('Edit', { file_path: 'app.py' }, { sessionId: 'child' });
    const read = edit('Read', { file_path: 'app.py' });
    const noInput = item('session.tool', { body: { name: 'Edit', is_error: false } });
    const noPath = edit('Edit', { old_string: 'a' });
    const malformed = item('session.tool', { body: null });
    const changed = file({ path: 'app.py', op: 'edit' });
    const items = [failed, outside, child, read, noInput, noPath, malformed, changed];
    expect(withoutFileCalls(items)).toEqual(items);
    expect(withoutFileCalls([])).toEqual([]);
  });

  it('keeps two edits in a row two changes with their diffs, while other file runs still fold', () => {
    const a = edit('Edit', { file_path: './a.py' });
    const fileA = file({ path: 'a.py', op: 'edit' });
    const b = edit('Write', { file_path: `${WORK}/b.py` });
    const fileB = file({ path: 'b.py', op: 'write' });
    const other = file({ path: 'b.py' }, { sessionId: 'child' });
    const several = file({ paths: ['a.py'] });
    const loose = [file({ path: 'c.py' }), file({ path: 'd.py' })];
    const unbound = edit('Edit', { file_path: 'u.py' }, { sessionId: null });
    const fileU = file({ path: 'u.py' }, { sessionId: null });
    const items = [a, fileA, b, fileB, other, several, ...loose, file(null), unbound, fileU];
    const edits = editedFiles(items);
    // each edit takes one file item; the record of several files after it stays part of the run
    expect([...edits]).toEqual([fileA.key, fileB.key, fileU.key]);
    const shown = groupFiles(withoutFileCalls(items), (entry) => edits.has(entry.key));
    expect(shown.map((entry) => entry.kind)).toEqual([
      'session.file',
      'session.file',
      'session.file',
      FILE_GROUP,
      'session.file',
    ]);
    expect(shown.slice(0, 2)).toEqual([fileA, fileB]);
    expect(editedFiles([])).toEqual(new Set());
  });

  it("pairs an edit with its own file item only, never with a checkout's file of the same path", () => {
    const checkout = [file({ path: 'x.py' }), file({ path: 'app.py' }), file({ path: 'y.py' })];
    const answer = item('session.output');
    const update = edit('Edit', { file_path: 'app.py' });
    const change = file({ path: 'app.py', op: 'edit' });
    const items = [...checkout, answer, update, change];
    const edits = editedFiles(items);
    expect([...edits]).toEqual([change.key]);
    const shown = groupFiles(withoutFileCalls(items), (entry) => edits.has(entry.key));
    expect(shown.map((entry) => entry.kind)).toEqual([FILE_GROUP, 'session.output', 'session.file']);
  });

  it('takes the file item the scanner reported just before the call, and leaves a call without one', () => {
    const scanned = file({ path: 's.py', op: 'edit' });
    const write = edit('Write', { file_path: 's.py' });
    // a second edit of the same path whose change was not journaled: the look back ends at the first call
    const again = edit('Edit', { file_path: 's.py' });
    const prompt = item('prompt');
    const late = edit('Edit', { file_path: 'q.py' });
    const items = [
      file({ path: 'q.py' }),
      item('session.output'),
      scanned,
      write,
      again,
      file({ paths: ['other.py'] }),
      prompt,
      late,
    ];
    expect([...editedFiles(items)]).toEqual([scanned.key]);
    expect(withoutFileCalls(items)).toEqual(items.filter((entry) => entry !== write));
  });

  it("leaves a checkout's file to its run while the edit's own file item has not arrived", () => {
    const checkout = [file({ path: 'x.py' }), file({ path: 'app.py' }), file({ path: 'y.py' })];
    const read = edit('Read', { file_path: 'app.py' });
    const update = edit('Edit', { file_path: 'app.py' });
    const items = [item('prompt'), ...checkout, read, update];
    expect(editedFiles(items)).toEqual(new Set());
    const shown = groupFiles(withoutFileCalls(items), (entry) => editedFiles(items).has(entry.key));
    expect(shown.map((entry) => entry.kind)).toEqual(['prompt', FILE_GROUP, 'session.tool', 'session.tool']);
    // an edit at the very start without its file item stays a call, and so does one after another path's batch
    const lone = edit('Edit', { file_path: 'l.py' });
    expect(withoutFileCalls([lone])).toEqual([lone]);
    const other = [
      file({ path: 'e.py' }, { sessionId: null }),
      edit('Edit', { file_path: 'f.py' }, { sessionId: null }),
    ];
    expect(withoutFileCalls(other)).toEqual(other);
  });

  it("takes the edit's file item from the scanner's batch before the call, past other files and hook summaries", () => {
    const own = file({ path: 'app.py', op: 'edit' });
    const built = file({ path: 'dist/app.js', op: 'write' });
    const summary = item('session.hook', { body: { event: 'PostToolUse', decision: 'summary' } });
    const update = edit('Edit', { file_path: 'app.py' });
    const items = [item('prompt'), own, built, summary, update, item('session.output')];
    const edits = editedFiles(items);
    expect([...edits]).toEqual([own.key]);
    const shown = groupFiles(withoutFileCalls(items), (entry) => edits.has(entry.key));
    expect(shown.map((entry) => entry.kind)).toEqual([
      'prompt',
      'session.file',
      'session.file',
      'session.hook',
      'session.output',
    ]);
    // another session's item in the batch is passed over
    const child = [
      file({ path: 'c.py' }),
      item('session.output', { sessionId: 'child' }),
      edit('Edit', { file_path: 'c.py' }),
    ];
    expect(withoutFileCalls(child)).toEqual(child.slice(0, 2));
  });

  it("passes over a subagent's items between the call and its file item, never a prompt or the session's own work", () => {
    const update = edit('Edit', { file_path: 'app.py' });
    const subagent = [item('session.output', { sessionId: 'child' }), call('Bash', false, { sessionId: 'child' })];
    const change = file({ path: 'app.py', op: 'edit' });
    const items = [update, ...subagent, change];
    expect([...editedFiles(items)]).toEqual([change.key]);
    expect(withoutFileCalls(items)).toEqual([...subagent, change]);
    // a prompt (also one journaled for another session) and a platform item without a session end the search
    const prompted = [update, item('prompt', { sessionId: 'child' }), change];
    expect(withoutFileCalls(prompted)).toEqual(prompted);
    const platform = [update, item('operation.result', { sessionId: null }), change];
    expect(withoutFileCalls(platform)).toEqual(platform);
  });

  it('gives one file item to one edit only', () => {
    const first = edit('Edit', { file_path: 't.py' });
    const change = file({ path: 't.py', op: 'edit' });
    const second = edit('Edit', { file_path: 't.py' });
    const items = [first, change, second];
    expect([...editedFiles(items)]).toEqual([change.key]);
    expect(withoutFileCalls(items)).toEqual([change, second]);
    // a call before another edit never reaches past it
    const earlier = edit('Edit', { file_path: 't.py' });
    expect(withoutFileCalls([earlier, second, change])).toEqual([earlier, change]);
  });

  it("never takes a formatter's or checkout's later file item that a tool call or an operation separates", () => {
    const scanned = file({ path: 'app.py', op: 'edit' });
    const update = edit('Edit', { file_path: 'app.py' });
    const checkout = item('session.tool', { body: { name: 'Bash', input: '{"command":"git checkout app.py"}' } });
    const operation = item('operation.params');
    const later = file({ path: 'app.py' });
    const items = [scanned, update, checkout, operation, later];
    expect([...editedFiles(items)]).toEqual([scanned.key]);
    expect(withoutFileCalls(items)).toEqual([scanned, checkout, operation, later]);
    // without the scanner's item the edit stays a call and the later file item stays in its run
    expect(editedFiles(items.slice(1))).toEqual(new Set());
  });
});

describe('turns', () => {
  it("ends every turn that is over with a line after the session's last own work", () => {
    const header = item('countdown', { source: 'countdown' });
    const first = item('prompt');
    const answer = item('session.output');
    const status = item('session.status', { source: 'transition' });
    // a platform event long after the answer (a work VM stopped for idleness) neither lengthens nor moves the turn
    const idle = item('workvm.state', { at: answer.at + 1_800_000 });
    const second = item('session.input');
    const lone = item('prompt');
    const third = item('prompt');
    const calls = [call('Read'), call('Bash')];
    const tool = item(TOOL_GROUP, { body: { items: calls } satisfies ToolGroupBody });
    const files = item(FILE_GROUP, { at: calls[1]!.at + 1, body: { files: [], last: calls[1]!.at + 5000 } });
    const out = turns([header, first, answer, status, idle, second, lone, third, tool, files], false);
    expect(out.map((row) => row.kind)).toEqual([
      'countdown',
      'prompt',
      'session.output',
      TURN,
      'session.status',
      'workvm.state',
      'session.input',
      'prompt',
      'prompt',
      TOOL_GROUP,
      FILE_GROUP,
      TURN,
    ]);
    expect(out[3]).toMatchObject({
      key: `w${first.key}`,
      at: answer.at,
      source: 'turn',
      body: { ms: answer.at - first.at },
    });
    expect(out[11]).toMatchObject({ key: `w${third.key}`, at: calls[1]!.at + 5000 });
    // a platform subagent runs on as a session of its own: its work neither lengthens the turn nor moves its line
    const subagent = { path: [1] } as unknown as TimelineItem['subagent'];
    const late = item('session.output', { sessionId: 'child', subagent, at: answer.at + 600_000 });
    const withChild = turns([first, answer, late], false);
    expect(withChild.map((row) => row.kind)).toEqual(['prompt', 'session.output', TURN, 'session.output']);
    expect(withChild[2]).toMatchObject({
      at: answer.at,
      sessionId: answer.sessionId,
      body: { ms: answer.at - first.at },
    });
    // a group ends with its last member, not with its first
    expect(turns([third, tool], false)[2]).toMatchObject({ at: calls[1]!.at, body: { ms: calls[1]!.at - third.at } });
    // the last turn still runs while the main session works
    expect(turns([first, answer], true).map((row) => row.kind)).toEqual(['prompt', 'session.output']);
    // a clock that went back counts as no time
    expect(turns([first, { ...answer, at: 0 }], false)[2]!.body).toEqual({ ms: 0 });
  });

  it('draws a prompt written during a turn before its own turn, counts from there and lets a withdrawn one take none', () => {
    const answer = (turn: number, overrides: Partial<TimelineItem> = {}) =>
      item('session.output', { body: { text: 'a', turn }, ...overrides });
    const first = item('prompt', { eventId: 'p1' });
    const a1 = answer(1);
    // written while turn 1 ran: delivered after it (queued), and another one withdrawn
    const queued = item('prompt', { eventId: 'p2' });
    const withdrawn = item('prompt', { eventId: 'p3' });
    const read = call('Read');
    const a2 = answer(1);
    const b1 = answer(2);
    const items = [first, a1, queued, withdrawn, read, a2, b1];
    const gone = new Set(['p3']);
    // the withdrawn prompt takes no turn and stays where it was written
    const ordered = deliveredOrder(items, gone);
    expect(ordered).toEqual([first, a1, withdrawn, read, a2, queued, b1]);
    // ordering is done once: a second pass changes nothing
    expect(deliveredOrder(ordered, gone)).toEqual(ordered);
    const out = turns(ordered, false, gone);
    expect(out.map((row) => row.kind)).toEqual([
      'prompt',
      'session.output',
      'prompt',
      'session.tool',
      'session.output',
      TURN,
      'prompt',
      'session.output',
      TURN,
    ]);
    // turn 1 lasts to its last answer, turn 2 from the end of turn 1, when the queued prompt was delivered
    expect(out[5]).toMatchObject({ key: `w${first.key}`, body: { ms: a2.at - first.at } });
    expect(out[8]).toMatchObject({ key: `w${queued.key}`, body: { ms: b1.at - a2.at } });
    // the running turn of the spinner began there too; without a prompt there is none
    expect(turnSince(items, gone)).toBe(a2.at);
    expect(turnSince([first, a1])).toBe(first.at);
    expect(turnSince([a1])).toBeNull();
    // the turn's own prompt on an earlier page: a prompt between two answers of the turn still waited for it
    expect(deliveredOrder([a1, queued, a2, b1])).toEqual([a1, a2, queued, b1]);
    // two prompts written during turn 1 both stand after it, in order
    const third = item('prompt', { eventId: 'p4' });
    const c1 = answer(3);
    expect(deliveredOrder([first, a1, queued, third, a2, b1, c1])).toEqual([first, a1, a2, queued, third, b1, c1]);
    // a prompt before a turn's first answer stays where it was written: the timeline cannot tell it from the turn's
    // own prompt – a turn that begins with tool calls, a turn without an answer (interrupted), a failed start retried
    const startsWithTools = [first, read, queued, call('Bash'), a1, b1];
    expect(deliveredOrder(startsWithTools)).toEqual(startsWithTools);
    const interrupted = call('Bash', true);
    expect(deliveredOrder([first, interrupted, queued, b1])).toEqual([first, interrupted, queued, b1]);
    const failed = item('session.status', { body: { state: 'failed' } });
    const retried = [first, failed, queued, read, answer(1, { sessionId: 'retry' }), answer(1, { sessionId: 'retry' })];
    expect(deliveredOrder(retried)).toEqual(retried);
    // a prompt after a turn's last answer stays: a withdrawn one before it, or a refused one, takes nothing from it
    expect(deliveredOrder([first, a1, withdrawn, queued, b1], gone)).toEqual([first, a1, withdrawn, queued, b1]);
    const refused = item('prompt', { eventId: 'p5' });
    expect(deliveredOrder([first, a1, refused, queued, b1, c1])).toEqual([first, a1, refused, queued, b1, c1]);
    expect(deliveredOrder([first, b1, queued, c1])).toEqual([first, b1, queued, c1]);
    // without turn numbers, after a turn's last answer, and for a subagent's answers nothing moves
    const plain = [first, item('session.output'), queued, item('session.output')];
    expect(deliveredOrder(plain)).toEqual(plain);
    expect(deliveredOrder([first, a1, queued, b1])).toEqual([first, a1, queued, b1]);
    const subagent = { path: [1] } as unknown as TimelineItem['subagent'];
    const nested = [first, answer(1, { subagent }), queued, answer(1, { subagent })];
    expect(deliveredOrder(nested)).toEqual(nested);
    const derived = [first, answer(1, { source: 'transition' }), queued, answer(1, { source: 'transition' })];
    expect(deliveredOrder(derived)).toEqual(derived);
    const odd = [first, item('session.output', { body: null }), queued, item('session.output', { body: null })];
    expect(deliveredOrder(odd)).toEqual(odd);
    // answers without a session move a prompt between them as well
    const loose = [answer(1, { sessionId: null }), answer(1, { sessionId: null })];
    expect(deliveredOrder([first, loose[0]!, queued, loose[1]!])).toEqual([first, loose[0], loose[1], queued]);
    // a prompt before any answer and an answer of another session start no move either
    expect(deliveredOrder([queued, a1, answer(1, { sessionId: 'other' })])).toEqual([
      queued,
      a1,
      expect.objectContaining({ sessionId: 'other' }),
    ]);
  });
});

describe('names and durations', () => {
  it("names Claude's models as Claude Code does and writes its durations", () => {
    expect(modelName('claude-opus-5-5')).toBe('Opus 5.5');
    expect(modelName('claude-sonnet-4-6')).toBe('Sonnet 4.6');
    expect(modelName('deepseek/deepseek-v4.1')).toBe('deepseek/deepseek-v4.1');
    expect(labelledModel('model-x-1', 'Model X 1')).toBe('Model X 1');
    for (const none of [undefined, null, '', 5]) expect(labelledModel('model-x-1', none)).toBe('model-x-1');
    expect(duration(0)).toBe('0s');
    expect(duration(59_999)).toBe('59s');
    expect(duration(185_000)).toBe('3m 5s');
    expect(duration(3_720_000)).toBe('1h 2m');
  });
});

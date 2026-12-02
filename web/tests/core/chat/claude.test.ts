// U-WEB-chat-claude (ADR-105 addendum of 2026-12-02): the pure part of Claude Code's look – the head and result of a
// tool call as Claude Code 2.1.330 writes them, a unified diff as numbered rows, the runs of tool calls its normal view
// folds into one line with their summary, the end of a turn, model names and durations.
import { describe, expect, it } from 'vitest';
import {
  diffRows,
  duration,
  groupTools,
  INTERRUPTED,
  mcpTool,
  modelName,
  parseInput,
  shortPath,
  textLines,
  TOOL_GROUP,
  type ToolGroupBody,
  toolHead,
  toolResult,
  toolSummary,
  TURN,
  turns,
} from '../../../src/core/chat/claude';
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

describe('diffs', () => {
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
      [TOOL_GROUP, `t${lone.key}`],
    ]);
    expect((grouped[1]!.body as ToolGroupBody).items).toEqual([read, hook, grep]);
    expect((grouped[7]!.body as ToolGroupBody).items).toEqual([lone, malformed]);
    // hook decisions without a tool call stay items of their own
    expect(groupTools([hook, lone])).toEqual([hook, lone]);
    expect(groupTools([])).toEqual([]);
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
    expect(toolSummary(run)).toEqual({
      parts: [
        { verb: 'read', target: null, count: 1 },
        { verb: 'searched', target: null, count: 2 },
        { verb: 'called', target: 'platform', count: 2 },
        { verb: 'called', target: 'WebSearch', count: 1 },
        { verb: 'called', target: 'github', count: 1 },
        { verb: 'called', target: '', count: 1 },
        { verb: 'ran', target: null, count: 1 },
      ],
      failed: 2,
    });
  });
});

describe('turns', () => {
  it('ends every turn that is over with a line after its last item', () => {
    const header = item('countdown', { source: 'countdown' });
    const first = item('prompt');
    const answer = item('session.output');
    const status = item('session.status', { source: 'transition' });
    const second = item('session.input');
    const lone = item('prompt');
    const third = item('prompt');
    const tool = item(TOOL_GROUP);
    const out = turns([header, first, answer, status, second, lone, third, tool], false);
    expect(out.map((row) => row.kind)).toEqual([
      'countdown',
      'prompt',
      'session.output',
      'session.status',
      TURN,
      'session.input',
      'prompt',
      'prompt',
      TOOL_GROUP,
      TURN,
    ]);
    expect(out[4]).toMatchObject({
      key: `w${first.key}`,
      at: answer.at,
      source: 'turn',
      body: { ms: answer.at - first.at },
    });
    expect(out[9]).toMatchObject({ key: `w${third.key}`, body: { ms: tool.at - third.at } });
    // the last turn still runs while the main session works
    expect(turns([first, answer], true).map((row) => row.kind)).toEqual(['prompt', 'session.output']);
    // a clock that went back counts as no time
    expect(turns([first, { ...answer, at: 0 }], false)[2]!.body).toEqual({ ms: 0 });
  });
});

describe('names and durations', () => {
  it("names Claude's models as Claude Code does and writes its durations", () => {
    expect(modelName('claude-opus-5-5')).toBe('Opus 5.5');
    expect(modelName('claude-sonnet-4-6')).toBe('Sonnet 4.6');
    expect(modelName('deepseek/deepseek-v4.1')).toBe('deepseek/deepseek-v4.1');
    expect(duration(0)).toBe('0s');
    expect(duration(59_999)).toBe('59s');
    expect(duration(185_000)).toBe('3m 5s');
    expect(duration(3_720_000)).toBe('1h 2m');
  });
});

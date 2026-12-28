// Pull-request addresses and the fixed instruction text (KOR-48, ADR-084 sections 1 and 3, v3 of ADR-1088 section 9).
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { NUMBER_MAX, parsePullAddress, pullKey, pullLabel, pullUrl, samePull } from '../../../src/core/pulls/address';
import { fixConflictsInstruction, INSTRUCTION_VERSION, reasonLine } from '../../../src/core/pulls/instruction';

describe('parsePullAddress', () => {
  it('reads the address of a pull request and the short form', () => {
    expect(parsePullAddress('https://github.com/Example-Org/Example.Repo/pull/17')).toEqual({
      repo: 'Example-Org/Example.Repo',
      number: 17,
    });
    expect(parsePullAddress('  https://www.github.com/a/b/pull/3/files\n')).toEqual({ repo: 'a/b', number: 3 });
    expect(parsePullAddress('https://github.com/a/b/pull/3#discussion_r1')).toEqual({ repo: 'a/b', number: 3 });
    expect(parsePullAddress('https://github.com/a/b/pull/3?w=1')).toEqual({ repo: 'a/b', number: 3 });
    expect(parsePullAddress('owner/name_x#42')).toEqual({ repo: 'owner/name_x', number: 42 });
    expect(parsePullAddress(`a/b#${NUMBER_MAX}`)).toEqual({ repo: 'a/b', number: NUMBER_MAX });
  });

  it('refuses everything else', () => {
    for (const text of [
      '',
      'http://github.com/a/b/pull/1',
      'https://gitlab.com/a/b/pull/1',
      'https://github.com/a/b/issues/1',
      'https://github.com/a/b/pull/0',
      'https://github.com/a/b/pull/12abc',
      'https://github.com/a/b/pull/1 extra',
      'https://github.com.evil/a/b/pull/1',
      'a/b#0',
      'a/b#',
      'a#1',
      'a/b/c#1',
      'a_b/c#1',
      `${'o'.repeat(40)}/b#1`,
      'a/.#1',
      'a/..#1',
      `a/b#${NUMBER_MAX + 1}`,
    ]) {
      expect(parsePullAddress(text)).toBeNull();
    }
    // surrounding white space is no part of the address
    expect(parsePullAddress('a/b#1 ')).toEqual({ repo: 'a/b', number: 1 });
  });

  it('derives the key, the label and the address on GitHub', () => {
    const ref = { repo: 'Example-Org/Repo', number: 5 };
    expect(pullKey(ref)).toBe('example-org/repo#5');
    expect(pullLabel(ref)).toBe('Example-Org/Repo#5');
    expect(pullUrl(ref)).toBe('https://github.com/Example-Org/Repo/pull/5');
    expect(samePull(ref, { repo: 'example-org/REPO', number: 5 })).toBe(true);
    expect(samePull(ref, { repo: 'example-org/repo', number: 6 })).toBe(false);
  });
});

const V3 = [
  'Platform instruction "fix merge conflicts" (v3, priority 1) for pull request Example-Org/Repo#17:',
  '0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits until step 9.',
  '1. Call github.merge_base with {"repo": "Example-Org/Repo", "number": 17} yourself, at once; never leave the merge to a subagent whose turn still runs, because an instruction reaches it only when that turn ends.',
  '2. If the result says up_to_date, say so and go on with step 9.',
  "3. If it is refused with workspace_dirty, neither wait nor discard anything: commit and push files that are finished work of this pull request and call it again; for any other files start a new subagent (subagent.request) at once, whose empty workspace takes steps 1 to 5 under the rules of step 8 and which then ends its turn with the pushed SHA as its answer. If it is refused with merge_unsupported, branch_protected or repo_not_allowed, say so with the refusal's message and go on with step 9.",
  '4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both sides; remove every conflict marker; record a decision for every conflict without markers.',
  "5. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the same branch, both at once and before any test: the base moves while a test run waits. Then tell a subagent that works on this branch that the branch moved (subagent.instruct); for the new subagent of step 3 the session that started it does this.",
  "6. After the push run the targeted tests of the files the merge changed, as far as the repository's rules allow them before a review, and repair what the merge broke in a further commit; the subagent of step 3 does this only as the next instruction of the session that started it.",
  "7. The merge commit is a new head. When nothing conflicted, or only Markdown and CSV files did, and nothing else was changed by hand, order no new review and post none: agent.dfx.swiss compares the two heads itself and keeps the reviews, and only the checks of the new head have to be green. Repeat the reviews the repository's rules require for a new head only when anything else changed, or when agent.dfx.swiss asks for one.",
  '8. Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with both sides and the repository, record it in the pull request and go on; where the sides exclude each other, keep what the newest order of a person decided. Ask nothing and leave no conflict to a person.',
  '9. Then go back to the work you were doing before this instruction.',
].join('\n');

const REASON = {
  baseRef: 'develop',
  baseSha: 'def4560000000000000000000000000000000001',
  headSha: 'abc1230000000000000000000000000000000002',
  orderId: '0190f000-0000-7000-8000-0000000000f1',
};

describe('fixConflictsInstruction', () => {
  it('is exactly the text v3 of ADR-1088 section 9, without the reason line for a person', () => {
    expect(INSTRUCTION_VERSION).toBe(3);
    expect(fixConflictsInstruction({ repo: 'Example-Org/Repo', number: 17 })).toBe(V3);
    expect(fixConflictsInstruction({ repo: 'a/b', number: 1 }).endsWith('\n')).toBe(false);
  });

  it('adds the reason line of the hub order with the first 12 characters of base tip and head', () => {
    const line =
      'Sent by agent.dfx.swiss because the pull request no longer merges into develop at def456000000 on head ' +
      'abc123000000 (order 0190f000-0000-7000-8000-0000000000f1).';
    expect(reasonLine(REASON)).toBe(line);
    expect(fixConflictsInstruction({ repo: 'Example-Org/Repo', number: 17 }, REASON)).toBe(`${V3}\n${line}`);
  });

  it('equals the newest text block of the ADR, placeholders filled', () => {
    const adr = readFileSync(
      join(
        import.meta.dirname,
        '../../../../docs/platform/adr/1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md',
      ),
      'utf8',
    );
    const block = adr.split('```text\n').at(-1)!.split('\n```', 1)[0]!;
    const filled = block
      .replaceAll('{repo}', 'Example-Org/Repo')
      .replaceAll('{number}', '17')
      .replace('{base_ref}', REASON.baseRef)
      .replace('{base_sha}', REASON.baseSha.slice(0, 12))
      .replace('{head_sha}', REASON.headSha.slice(0, 12))
      .replace('{order_id}', REASON.orderId);
    expect(fixConflictsInstruction({ repo: 'Example-Org/Repo', number: 17 }, REASON)).toBe(filled);
  });
});

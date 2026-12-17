// U-WEB-work-keys (ADR-906 section 2, "Keys everywhere"; WM-06): the keys in a sealed text - found where they stand
// alone, of a prefix the reader opened - and their resolution through the hub's route of a key (WM-03): the current
// holder of a prefix before a former one, never a guess between two.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { KEY_NUMBER_MAX, keyPieces, knownPrefix, resolutionOrder, resolveKey } from '../../../src/core/work/keys';
import { selectWorkNames, type WorkNames } from '../../../src/core/work/names';
import { FakeClient } from '../tasks/world';
import { OTHER_TOPIC, putSealed, sealed, TOPIC } from './fixtures';

const ORG = 'org-1';
const THIRD = '0190f000-0000-7000-8000-00000000c003';

function namesOf(entries: [string, string, string[]][]): WorkNames {
  const store = createStore();
  putSealed(
    store,
    ORG,
    entries.map(([topic, key, former], index) =>
      sealed(ORG, index + 1, 'topic.key', topic, { key, former_keys: former }),
    ),
  );
  return selectWorkNames(ORG)(store.getState());
}

describe('the keys of a text', () => {
  const known = (prefix: string) => ['SEC', 'OPS', 'A1'].includes(prefix);

  it('finds a key that stands alone, of a known prefix, and keeps the text whole', () => {
    const text = 'See SEC-12, (OPS-007) and A1-3. Not sec-1, SEC-0, XSEC-1, SEC-12a, SEC-1-2, a/SEC-4 or NONE-5.';
    const pieces = keyPieces(text, known);
    expect(pieces.map((piece) => piece.text).join('')).toBe(text);
    expect(pieces.filter((piece) => piece.kind === 'key')).toEqual([
      { kind: 'key', text: 'SEC-12', prefix: 'SEC', number: 12 },
      { kind: 'key', text: 'OPS-007', prefix: 'OPS', number: 7 },
      { kind: 'key', text: 'A1-3', prefix: 'A1', number: 3 },
    ]);
  });

  it('answers a text without a key as one piece, and an empty text as none', () => {
    expect(keyPieces('nothing here', known)).toEqual([{ kind: 'text', text: 'nothing here' }]);
    expect(keyPieces('SEC-1', known)).toEqual([{ kind: 'key', text: 'SEC-1', prefix: 'SEC', number: 1 }]);
    expect(keyPieces('', known)).toEqual([]);
    expect(keyPieces('SEC-1', () => false)).toEqual([{ kind: 'text', text: 'SEC-1' }]);
  });

  it('knows a current and a former prefix', () => {
    const found = namesOf([[TOPIC, 'SEC', ['OPS']]]);
    expect([knownPrefix(found, 'SEC'), knownPrefix(found, 'OPS'), knownPrefix(found, 'DEV')]).toEqual([
      true,
      true,
      false,
    ]);
  });
});

describe('the resolution of a key', () => {
  it('goes through the current holder of a prefix, then through a former one', () => {
    const found = namesOf([
      [TOPIC, 'SEC', ['OPS']],
      [OTHER_TOPIC, 'OPS', []],
    ]);
    expect(resolutionOrder(found, 'OPS')).toEqual([OTHER_TOPIC, TOPIC]);
    expect(resolutionOrder(found, 'SEC')).toEqual([TOPIC]);
    expect(resolutionOrder(found, 'NONE')).toEqual([]);
  });

  it('refuses a prefix two topics hold alike', () => {
    expect(
      resolutionOrder(
        namesOf([
          [TOPIC, 'SEC', []],
          [OTHER_TOPIC, 'SEC', []],
        ]),
        'SEC',
      ),
    ).toBeNull();
    expect(
      resolutionOrder(
        namesOf([
          [TOPIC, 'A', ['SEC']],
          [OTHER_TOPIC, 'B', ['SEC']],
        ]),
        'SEC',
      ),
    ).toBeNull();
    // one current holder wins over two former ones, which are then not asked
    expect(
      resolutionOrder(
        namesOf([
          [TOPIC, 'SEC', []],
          [OTHER_TOPIC, 'B', ['SEC']],
          [THIRD, 'C', ['SEC']],
        ]),
        'SEC',
      ),
    ).toEqual([TOPIC]);
  });

  it('asks the hub and opens the task it names', async () => {
    const found = namesOf([
      [TOPIC, 'SEC', ['OPS']],
      [OTHER_TOPIC, 'OPS', []],
    ]);
    const client = new FakeClient();
    // the current holder does not know number 9; the former one does
    client.on(`GET /v1/orgs/${ORG}/topics/${TOPIC}/keys/9`, () => ({ task_id: 'task-9', current: false }));
    // OPS is a former prefix of the topic that answered: the key is a former one (WM-08 says so in the link form)
    expect(await resolveKey({ client }, ORG, found, 'OPS', 9)).toEqual({
      status: 'found',
      task: 'task-9',
      former: true,
    });
    expect(client.calls.map((call) => call.target)).toEqual([
      `/v1/orgs/${ORG}/topics/${OTHER_TOPIC}/keys/9`,
      `/v1/orgs/${ORG}/topics/${TOPIC}/keys/9`,
    ]);
    expect(await resolveKey({ client }, ORG, found, 'SEC', 10)).toEqual({ status: 'missed', reason: 'not_found' });
  });

  it('names why a key opens nothing', async () => {
    const found = namesOf([[TOPIC, 'SEC', []]]);
    const client = new FakeClient();
    for (const number of [0, -1, KEY_NUMBER_MAX + 1, 1.5]) {
      expect(await resolveKey({ client }, ORG, found, 'SEC', number)).toEqual({
        status: 'missed',
        reason: 'not_found',
      });
    }
    expect(client.calls).toHaveLength(0);
    const twice = namesOf([
      [TOPIC, 'SEC', []],
      [OTHER_TOPIC, 'SEC', []],
    ]);
    expect(await resolveKey({ client }, ORG, twice, 'SEC', 1)).toEqual({ status: 'missed', reason: 'ambiguous' });
    client.on(`GET /v1/orgs/${ORG}/topics/${TOPIC}/keys/1`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await resolveKey({ client }, ORG, found, 'SEC', 1)).toEqual({ status: 'missed', reason: 'unavailable' });
    client.on(`GET /v1/orgs/${ORG}/topics/${TOPIC}/keys/2`, () => {
      throw new Error('network');
    });
    expect(await resolveKey({ client }, ORG, found, 'SEC', 2)).toEqual({ status: 'missed', reason: 'unavailable' });
    client.on(`GET /v1/orgs/${ORG}/topics/${TOPIC}/keys/3`, () => ({ current: true }));
    expect(await resolveKey({ client }, ORG, found, 'SEC', 3)).toEqual({ status: 'missed', reason: 'unavailable' });
    expect(await resolveKey({ client }, ORG, found, 'SEC', KEY_NUMBER_MAX)).toEqual({
      status: 'missed',
      reason: 'not_found',
    });
  });
});

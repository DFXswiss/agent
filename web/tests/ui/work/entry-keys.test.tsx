// U-WEB-work-entry-keys (ADR-906 section 2; WM-06): a whiteboard entry shows its plain text while the Markdown chunk
// loads and the Markdown a moment later. Each key link is mounted once: the plain text links no key, the Markdown
// does - so the first press and the keyboard focus on a key link are not lost to the swap. (A file of its own: the
// first render of the lazily loaded Markdown in this module is the one that waits for its chunk.)
import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { BoardEntry } from '../../../src/core/whiteboards/project';
import { EntryContext, EntryItem } from '../../../src/ui/whiteboard/EntryItem';
import { names, putSealed } from '../../core/work/fixtures';
import { mountWork, workWorld } from './world';

const ENTRY: BoardEntry = {
  type: 'entry',
  key: 'e1',
  id: '0190f000-0000-7000-8000-00000000e001',
  seq: 1,
  author: 'someone',
  createdAt: 0,
  updatedAt: 0,
  text: 'See SEC-12 and https://example.com/.',
  edited: false,
  deleted: false,
  latestEventId: 'ev1',
  versions: [],
};

const ACTIONS = {
  writer: false,
  name: () => 'Someone',
  onEdit: () => Promise.resolve(),
  onDelete: () => Promise.resolve(),
  onHistory: () => undefined,
};

describe('a whiteboard entry while its Markdown loads', () => {
  it('links no key in the plain text it shows meanwhile, and the key once in the Markdown', async () => {
    const t = await workWorld();
    putSealed(t.store, t.org, names(t.org));
    mountWork(
      t,
      <EntryContext.Provider value={ACTIONS}>
        <EntryItem item={ENTRY} />
      </EntryContext.Provider>,
    );
    // the first render waits for the chunk: the plain text, its address a link, its key no link
    const text = screen.getByTestId('whiteboard.item.text');
    expect(within(text).queryByTestId('markdown')).toBeNull();
    expect(text).toHaveTextContent('See SEC-12 and https://example.com/.');
    expect(within(text).queryByTestId('work.keyref')).toBeNull();
    // the Markdown: the key is a link, once
    const markdown = await within(text).findByTestId('markdown');
    expect(
      within(markdown)
        .getAllByTestId('work.keyref')
        .map((node) => node.textContent),
    ).toEqual(['SEC-12']);
  });
});

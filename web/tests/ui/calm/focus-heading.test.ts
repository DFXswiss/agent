// U-WEB-calm-read-state (06-web.md section 9; WM-18): where the focus goes when the words of a failed read go - the
// page's heading after the commit that rendered it, the content while the heading is not there yet, never a focus the
// person moved meanwhile.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { focusHeadingAfter, HEADING_WAIT_MS } from '../../../src/ui/a11y/focusHeading';

afterEach(() => {
  vi.useRealTimers();
  document.body.replaceChildren();
});

/** The content container of the shell's layout (`CONTENT_ID`), with `html` inside. */
function content(html = ''): HTMLElement {
  const box = document.createElement('div');
  box.id = 'content';
  box.tabIndex = -1;
  box.innerHTML = html;
  document.body.append(box);
  return box;
}

const heading = (): HTMLElement => {
  const h1 = document.createElement('h1');
  h1.textContent = 'Topics';
  return h1;
};

describe('the focus after a failed read', () => {
  it('goes to the heading after the commit, with and without the content container', async () => {
    vi.useFakeTimers();
    // without the layout's container the document is searched
    document.body.append(heading());
    focusHeadingAfter();
    // not before the commit is done
    expect(document.activeElement).toBe(document.body);
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(document.querySelector('h1'));
    expect(document.querySelector('h1')).toHaveAttribute('tabindex', '-1');
    document.body.replaceChildren();
    const box = content('<main><h1>Topics</h1></main>');
    focusHeadingAfter();
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(box.querySelector('h1'));
  });

  it('waits for a late heading with the focus on the content, and stops waiting after a while', async () => {
    vi.useFakeTimers();
    const box = content();
    focusHeadingAfter();
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(box);
    // a change without a heading moves nothing
    box.append(document.createElement('p'));
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(box);
    box.append(heading());
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(box.querySelector('h1'));
    // no heading within the wait: the content keeps the focus, a heading after it moves nothing
    document.body.replaceChildren();
    const other = content();
    focusHeadingAfter();
    await vi.advanceTimersByTimeAsync(HEADING_WAIT_MS);
    other.append(heading());
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(other);
  });

  it('never takes a focus the person moved meanwhile, and leaves the body when there is no container', async () => {
    vi.useFakeTimers();
    const box = content('<button>Elsewhere</button>');
    box.querySelector('button')!.focus();
    focusHeadingAfter();
    await vi.advanceTimersByTimeAsync(0);
    box.append(heading());
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(box.querySelector('button'));
    document.body.replaceChildren();
    // no container and no heading yet: nothing is focused until the heading comes
    focusHeadingAfter();
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(document.body);
    document.body.append(heading());
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(document.querySelector('h1'));
  });
});

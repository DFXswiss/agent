// How the text protocol of a task sits on the screen (06-web.md section 5.2a, KONZEPT E-43; fixed by pull request
// #1014 of 2026-12-12):
//
// - `useFollowEnd`: the protocol opens at its newest line, like a terminal or a chat, and stays there while new lines
//   arrive. Once the person scrolls away from the end it no longer moves (`away`), and `toNewest` brings it back and
//   follows again. While the person is away, the first line that begins in view stays where it is: its place is noted on
//   every scroll, and when the content changes (a further page of the list, which `ScrollKeeper` of `WindowedList`
//   corrects at once, and lines that begin above the view and that the browser draws only later at their real height)
//   the box scrolls back by the distance that line moved. Browsers with scroll anchoring do the same themselves; Safari
//   before 27 has none.
// - `useFillHeight`: in the page frame the protocol fills the height the window has left below its top, so its own box
//   scrolls and the input stays docked at its bottom instead of the page growing with every line.
// - `FullScreen`: whether the protocol page lies over the whole window (`ProtocolPage` of the task page); the status
//   line then names what the first Esc does there.
import { createContext, type RefObject, useLayoutEffect, useRef, useState } from 'react';
import { lineBelowFirst } from '../../lists/ends';

/** Whether the protocol page lies over the whole window (module comment). */
export const FullScreen = createContext(false);

/** A line of the protocol and its distance from the top of the scroll box. */
interface Line {
  readonly key: string;
  readonly offset: number;
}

/** The first line that begins in view; when it is the first of all, the session's header, also the line in view `gap` rows below. */
interface Anchor extends Line {
  readonly below: (Line & { readonly gap: number }) | null;
}

const rowsOf = (node: Element): HTMLElement[] => [...node.querySelectorAll<HTMLElement>('[data-key]')];

/** The first line that begins in the visible part of `node`, with its distance from the top edge: a line that begins
 *  above that edge may still get its real height, which moves every line below it. Without one, the line that fills the
 *  view. */
function firstInView(node: Element): Anchor | null {
  const { top: edge, bottom } = node.getBoundingClientRect();
  const rows = rowsOf(node);
  const begins = (item: HTMLElement) => {
    const { top } = item.getBoundingClientRect();
    return top >= edge && top < bottom;
  };
  const row = rows.find(begins) ?? rows.find((item) => item.getBoundingClientRect().bottom > edge);
  if (row === undefined) return null;
  const line = (item: HTMLElement): Line => ({
    key: item.dataset.key!,
    offset: item.getBoundingClientRect().top - edge,
  });
  const gap = row === rows[0] ? lineBelowFirst(rows, edge, bottom) : -1;
  return { ...line(row), below: gap < 0 ? null : { ...line(rows[gap]!), gap } };
}

/** Scrolls `node` so that the line of `anchor` is again at its distance from the top edge (when it is still shown): the
 *  line below the header once older lines came in between the two. */
function keep(node: Element, anchor: Anchor): void {
  const rows = rowsOf(node);
  const at = rows.findIndex((item) => item.dataset.key === anchor.key);
  if (at < 0) return;
  const { below } = anchor;
  const parted = below === null ? -1 : rows.findIndex((item) => item.dataset.key === below.key);
  const [row, offset] =
    below !== null && parted - at > below.gap ? [rows[parted]!, below.offset] : [rows[at]!, anchor.offset];
  node.scrollTop += row.getBoundingClientRect().top - node.getBoundingClientRect().top - offset;
}

/** The protocol counts as "at the end" within this many CSS pixels. */
export const END_SLACK_PX = 24;

/** The least height of the framed protocol: a small window still shows lines and the input. */
export const MIN_HEIGHT_PX = 320;

/** Whether `node` is scrolled to its end. */
export function atEnd(node: Element): boolean {
  return node.scrollHeight - node.scrollTop - node.clientHeight <= END_SLACK_PX;
}

function scrollToEnd(node: Element): void {
  node.scrollTop = node.scrollHeight;
}

/** The height that fills the window below the top of `node`, above the shell's bottom padding (the bottom navigation
 *  or the on-screen keyboard), at least `MIN_HEIGHT_PX`. */
export function fillHeight(node: HTMLElement): number {
  const top = node.getBoundingClientRect().top + window.scrollY;
  const shell = node.closest<HTMLElement>('[data-testid="shell.layout"]');
  const bottom = shell === null ? 0 : parseFloat(getComputedStyle(shell).paddingBottom) || 0;
  return Math.max(MIN_HEIGHT_PX, Math.floor(window.innerHeight - top - bottom));
}

function setHeight(node: HTMLElement, height: string): void {
  node.style.height = height;
}

/** A scroll box (`box`, its ref) around its content (`content`) that keeps to its end while it is there (module
 *  comment). */
export function useFollowEnd(): {
  readonly box: RefObject<HTMLDivElement>;
  readonly content: RefObject<HTMLDivElement>;
  readonly away: boolean;
  readonly toNewest: () => void;
} {
  const box = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const anchor = useRef<Anchor | null>(null);
  const [away, setAway] = useState(false);
  useLayoutEffect(() => {
    const node = box.current!;
    const inner = content.current!;
    // at the end: to the end again; away: the first line in view back to its place
    const pin = () => {
      if (follow.current) scrollToEnd(node);
      else if (anchor.current !== null) keep(node, anchor.current);
    };
    const onScroll = () => {
      follow.current = atEnd(node);
      anchor.current = follow.current ? null : firstInView(node);
      setAway(!follow.current);
    };
    // the first lines and every later change of the content: new lines, a folded run opened, a page loaded
    pin();
    node.addEventListener('scroll', onScroll, { passive: true });
    const changes = new MutationObserver(pin);
    changes.observe(node, { childList: true, subtree: true, characterData: true });
    // a change of size without a change of the DOM: the window, full screen, fonts, rows drawn late
    const sizes = new ResizeObserver(pin);
    sizes.observe(node);
    sizes.observe(inner);
    return () => {
      node.removeEventListener('scroll', onScroll);
      changes.disconnect();
      sizes.disconnect();
    };
  }, []);
  const toNewest = () => {
    const node = box.current!;
    follow.current = true;
    setAway(false);
    // rows the list window holds back (after "Show earlier items") come first: its own jump shows them and focuses the
    // newest row; else the newest row takes the focus here, since the control that had it goes away (as the list's
    // own jump does it, without scrolling)
    const latest = node.querySelector<HTMLButtonElement>('[data-testid="chat.latest"]');
    if (latest !== null) latest.click();
    else rowsOf(node).at(-1)?.focus({ preventScroll: true });
    scrollToEnd(node);
  };
  return { box, content, away, toNewest };
}

/** A page (`page`, its ref) with the height of `fillHeight` while `on`, again on every change of the window or the
 *  page. */
export function useFillHeight(on: boolean): RefObject<HTMLElement> {
  const page = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const node = page.current!;
    if (!on) return undefined;
    const fit = () => setHeight(node, `${fillHeight(node)}px`);
    fit();
    window.addEventListener('resize', fit);
    // a banner above it that comes or goes, the bottom navigation, the keyboard
    const sizes = new ResizeObserver(fit);
    sizes.observe(document.body);
    return () => {
      window.removeEventListener('resize', fit);
      sizes.disconnect();
      setHeight(node, '');
    };
  }, [on]);
  return page;
}

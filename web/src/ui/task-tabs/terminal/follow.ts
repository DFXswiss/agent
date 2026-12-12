// How the text protocol of a task sits on the screen (06-web.md section 5.2a, KONZEPT E-43; fixed by pull request
// #1014 of 2026-12-12):
//
// - `useFollowEnd`: the protocol opens at its newest line, like a terminal or a chat, and stays there while new lines
//   arrive. Once the person scrolls away from the end it no longer moves (`away`), and `toNewest` brings it back and
//   follows again. Loading earlier lines keeps the reading position (`ScrollKeeper` of `WindowedList`): the person is
//   away from the end then, so nothing here moves the protocol.
// - `useFillHeight`: in the page frame the protocol fills the height the window has left below its top, so its own box
//   scrolls and the input stays docked at its bottom instead of the page growing with every line.
import { type RefObject, useLayoutEffect, useRef, useState } from 'react';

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
  const [away, setAway] = useState(false);
  useLayoutEffect(() => {
    const node = box.current!;
    const inner = content.current!;
    const pin = () => {
      if (follow.current) scrollToEnd(node);
    };
    const onScroll = () => {
      follow.current = atEnd(node);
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
    // rows the list window holds back (after "Show earlier items") come first: its own jump shows them
    node.querySelector<HTMLButtonElement>('[data-testid="chat.latest"]')?.click();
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

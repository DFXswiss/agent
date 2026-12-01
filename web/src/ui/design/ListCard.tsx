import { Children, type ReactNode, useLayoutEffect, useRef, useState } from 'react';

export interface ListCardProps {
  readonly title: string;
  readonly fact?: ReactNode;
  readonly children?: ReactNode;
  readonly empty: ReactNode;
  readonly foot?: ReactNode;
  readonly testId: string;
}

/** A card whose rows grow to 480 px and then scroll inside the card. */
export function ListCard({ title, fact, children, empty, foot, testId }: ListCardProps) {
  const rows = useRef<HTMLDivElement>(null);
  const [scrolls, setScrolls] = useState(false);
  const visibleChildren = Children.toArray(children);
  const hasRows = visibleChildren.length > 0;
  useLayoutEffect(() => {
    const node = rows.current;
    if (node === null || typeof ResizeObserver === 'undefined') {
      setScrolls(false);
      return undefined;
    }
    const measure = () => setScrolls(node.scrollHeight > node.clientHeight);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [children, hasRows]);
  return (
    <section className="dw-card dw-list-card" data-testid={testId}>
      <header className="dw-lc-head">
        <h2>{title}</h2>
        {fact !== undefined && <span>{fact}</span>}
      </header>
      <div ref={rows} className={`dw-lc-rows${scrolls ? ' dw-scrolls' : ''}`} data-testid={`${testId}.rows`}>
        {hasRows ? visibleChildren : empty}
      </div>
      {foot !== undefined && <footer className="dw-lc-foot">{foot}</footer>}
    </section>
  );
}

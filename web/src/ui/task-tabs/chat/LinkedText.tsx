// Plain text with its bare URLs as links (06-web.md section 2.1): prompts, the plain text shown until the Markdown
// chunk is loaded, the question on the home screen and the texts of operation cards. The text stays React text (never
// HTML or Markdown); `linkParts` keeps only URLs that `safeUrl` keeps, of `schemes` (default `http:`, `https:`,
// `mailto:`; texts from GitHub pass `https:` only). Links open in a new tab with `LINK_REL`; they are inline targets
// inside running text (WCAG 2.5.8 exception, decision WEB-13). While the hub has work management on, a task's key in
// the text outside a URL is a link to that task (`KeyedText`, ADR-906 section 2; work package WM-06); off, and for a
// reader who cannot open the organization's sealed events, the text renders exactly as before.
import { Fragment } from 'react';
import { LINK_REL, linkParts } from '../../../core/chat/links';
import { KeyedText, useKeyScope } from '../../work/KeyText';

export const HTTPS_ONLY: ReadonlySet<string> = new Set(['https:']);

export function LinkedText({
  text,
  schemes,
  keys = true,
}: {
  readonly text: string;
  readonly schemes?: Iterable<string>;
  /**
   * Whether a key is a link (`false`: the text shown only while the Markdown chunk loads, which the Markdown replaces
   * a moment later - a key link there would be mounted twice, and the focus and a press on it lost with the first).
   */
  readonly keys?: boolean;
}) {
  const found = useKeyScope();
  const scope = keys ? found : null;
  return (
    <>
      {linkParts(text, schemes === undefined ? undefined : new Set(schemes)).map((part, index) =>
        part.kind === 'text' ? (
          <Fragment key={index}>{scope === null ? part.text : <KeyedText text={part.text} scope={scope} />}</Fragment>
        ) : (
          <a
            key={index}
            className="text-blue-800 underline"
            href={part.href}
            rel={LINK_REL}
            target="_blank"
            data-inline-link=""
          >
            {part.href}
          </a>
        ),
      )}
    </>
  );
}

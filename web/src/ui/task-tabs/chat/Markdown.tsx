// Markdown of chat outputs and whiteboard entries (06-web.md section 2.1): `react-markdown` with GitHub Flavored
// Markdown (`remark-gfm`, ADR-104: bare URLs, tables, strikethrough, task lists, footnotes) and without raw HTML
// (`skipHtml`, no `rehype-raw`), links only to `http(s):`/`mailto:` with `rel="noopener noreferrer nofollow"` in a new
// tab (`core/chat/links.ts`); images are shown as links (the CSP allows no foreign images, and a remote image would
// reveal the reader). Code blocks and tables scroll in a box of their own that the keyboard reaches (section 12).
// Loaded lazily (section 12.2).
import { createContext, type CSSProperties, type ReactNode, useContext, useMemo } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { imageLabel, LINK_REL, safeUrl } from '../../../core/chat/links';
import { KeyRef, type KeyScope, keyOfHref, remarkKeys, useKeyScope } from '../../work/KeyText';

function Link({ href, children }: { readonly href: string; readonly children?: ReactNode }) {
  const url = safeUrl(href);
  if (url === null) return <span data-testid="markdown.link-removed">{children}</span>;
  return (
    <a href={url} rel={LINK_REL} target="_blank">
      {children}
    </a>
  );
}

// a column's alignment (`:--`, `:-:`, `--:`) as a class: no inline style (CSP of 03-api.md section 1)
const ALIGN: Readonly<Record<string, string>> = { left: 'text-left', center: 'text-center', right: 'text-right' };
const cell = (style: CSSProperties | undefined) =>
  `border border-gray-300 px-2 py-1 align-top ${ALIGN[String(style?.textAlign)] ?? 'text-left'}`;

const COMPONENTS: Components = {
  h1: ({ children }) => <h1 className="text-lg font-semibold">{children}</h1>,
  h2: ({ children }) => <h2 className="text-base font-semibold">{children}</h2>,
  h3: ({ children }) => <h3 className="font-semibold">{children}</h3>,
  ul: ({ children }) => <ul className="list-disc pl-6">{children}</ul>,
  ol: ({ children }) => <ol className="list-decimal pl-6">{children}</ol>,
  // a scroll box of its own on narrow screens, reachable with the keyboard (06-web.md section 12)
  pre: ({ children }) => (
    <pre className="max-w-full overflow-x-auto rounded bg-gray-100 p-2 text-sm" tabIndex={0}>
      {children}
    </pre>
  ),
  table: ({ children }) => (
    <div className="max-w-full overflow-x-auto" tabIndex={0} data-testid="markdown.table">
      <table className="border-collapse text-sm [overflow-wrap:normal]">{children}</table>
    </div>
  ),
  th: ({ children, style }) => <th className={`${cell(style)} bg-gray-100 font-semibold`}>{children}</th>,
  td: ({ children, style }) => <td className={cell(style)}>{children}</td>,
  code: ({ children }) => <code className="font-mono text-[0.875em]">{children}</code>,
  blockquote: ({ children }) => (
    <blockquote className="border-l-4 border-gray-300 pl-4 text-gray-600">{children}</blockquote>
  ),
  a: ({ href, children }) => <Link href={String(href)}>{children}</Link>,
  img: ({ src, alt }) => <Link href={String(src)}>{imageLabel(alt, src)}</Link>,
};

const PLUGINS = [remarkGfm];

/** The key scope of the text being rendered, for the one link component of keys (`KEYED`). */
const KeyScopeContext = createContext<KeyScope | null>(null);

/**
 * A link of the text: a key link where the remark plugin wrote one, else the link as before. One component for every
 * render, its scope from the context: a component made per scope would be a new type whenever the names are read
 * again, and React would mount every key link anew - its message and the keyboard focus gone (WM-06).
 */
function KeyedLink({
  href,
  children,
}: {
  readonly href?: string | undefined;
  readonly children?: ReactNode | undefined;
}) {
  // `KEYED` is used only with a scope (`Markdown`)
  const scope = useContext(KeyScopeContext)!;
  // a mention `@[<name>](user:<id>)` (ADR-906 section 9; WM-17): the name, marked, never a link
  if (/^user:[0-9a-f-]{36}$/.test(String(href))) {
    return (
      <span
        className="font-medium text-theme-accent-text"
        data-testid="markdown.mention"
        data-user={String(href).slice(5)}
      >
        {children}
      </span>
    );
  }
  const key = keyOfHref(String(href));
  return key === null ? (
    <Link href={String(href)}>{children}</Link>
  ) : (
    <KeyRef scope={scope} text={key.text} prefix={key.prefix} number={key.number} />
  );
}

const KEYED: Components = { ...COMPONENTS, a: KeyedLink };

/**
 * While the hub has work management on, a task's key in the text - not in a link or code - is a link to that task
 * (`remarkKeys`, ADR-906 section 2; work package WM-06), and a mention reads as the marked name (WM-17); off, and for
 * a reader who cannot open the organization's sealed events, the text renders exactly as before.
 */
export default function Markdown({ text }: { readonly text: string }) {
  const scope = useKeyScope();
  const plugins = useMemo(() => (scope === null ? PLUGINS : [remarkGfm, remarkKeys(scope)]), [scope]);
  return (
    <div className="flex min-w-0 flex-col gap-2 [overflow-wrap:anywhere]" data-testid="markdown">
      <KeyScopeContext.Provider value={scope}>
        <ReactMarkdown
          skipHtml
          remarkPlugins={plugins}
          urlTransform={(url) => url}
          components={scope === null ? COMPONENTS : KEYED}
        >
          {text}
        </ReactMarkdown>
      </KeyScopeContext.Provider>
    </div>
  );
}

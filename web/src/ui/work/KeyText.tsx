// The key link in sealed text (ADR-906 section 2, "Keys everywhere"; work package WM-06): in a prompt (`LinkedText`),
// an agent's output and a whiteboard entry (`Markdown`) and a task's description, a key of a topic the reader has
// opened becomes a link and the text stays unchanged (`keyPieces` of `core/work/keys.ts`). The link resolves the key
// when it is followed - the hub's resolution of a key (WM-03) - and opens the task; a key that names no task the reader
// reads, or two, says so beside it and opens nothing.
//
// The organization is the one of the page (`/o/:org/…`, `/support/:org/…`). While work management is off, for a reader
// who cannot open the organization's sealed events (invariant 16: a key stays plain text) and outside an organization's
// page, nothing is linked and every text renders exactly as before.
import { Fragment, useContext, useEffect, useMemo, useState } from 'react';
import { UNSAFE_RouteContext, useNavigate } from 'react-router-dom';
import { workManagementOn } from '../../core/work/features';
import { type KeyMiss, keyPieces, knownPrefix, resolveKey } from '../../core/work/keys';
import { loadWorkNames, orgSealed, selectWorkNames, type WorkNames } from '../../core/work/names';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv, useAppEnvOrNull } from '../shell/context';
import '../../core/i18n/lazy/work';

/** What the key links of a page need: its organization and the names its reader opened; null: link nothing. */
export interface KeyScope {
  readonly org: string;
  readonly names: WorkNames;
}

const nothing = (): null => null;

/**
 * The key scope of the current page (module comment). The text renderers are also rendered outside the app and outside
 * a route (their own tests, a lazily loaded part), so this asks both without requiring them: there it links nothing.
 */
export function useKeyScope(): KeyScope | null {
  const env = useAppEnvOrNull();
  const { matches } = useContext(UNSAFE_RouteContext);
  const org = matches.at(-1)?.params.org ?? null;
  const store = env?.app.store;
  const readable = useStore(
    env === null || org === null ? nothing : (state) => workManagementOn(state) && orgSealed(org)(state),
    store,
  );
  useEffect(() => {
    if (env !== null && org !== null && readable) void loadWorkNames(env.app.tasks, org).catch(() => undefined);
  }, [env, org, readable]);
  const names = useStore(readable && org !== null ? selectWorkNames(org) : nothing, store);
  return useMemo(() => (org === null || names === null ? null : { org, names }), [org, names]);
}

/** One key in a text as a link that resolves it when followed (module comment). */
export function KeyRef({
  scope,
  text,
  prefix,
  number,
}: {
  readonly scope: KeyScope;
  readonly text: string;
  readonly prefix: string;
  readonly number: number;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const navigate = useNavigate();
  const [state, setState] = useState<'idle' | 'resolving' | KeyMiss>('idle');
  const open = async () => {
    setState('resolving');
    const found = await resolveKey(app.tasks, scope.org, scope.names, prefix, number);
    if (found.status === 'found') {
      setState('idle');
      navigate(`/o/${encodeURIComponent(scope.org)}/t/${encodeURIComponent(found.task)}`);
    } else {
      setState(found.reason);
    }
  };
  return (
    <>
      <button
        type="button"
        className="inline font-semibold text-theme-accent-text underline decoration-1 underline-offset-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus disabled:cursor-wait"
        onClick={() => void open()}
        disabled={state === 'resolving'}
        aria-label={t('work.key.label', { key: text })}
        data-testid="work.keyref"
        data-key={text}
        data-inline-link=""
      >
        {text}
      </button>
      {state !== 'idle' && (
        <span
          role="status"
          className={`ml-1 text-xs ${state === 'resolving' ? 'text-theme-text-muted' : 'text-theme-danger-text'}`}
          data-testid="work.keyref.state"
          data-state={state}
        >
          {t(state === 'resolving' ? 'work.key.resolving' : `work.key.${state}`, { key: text })}
        </span>
      )}
    </>
  );
}

/** Plain text with the keys of `scope` as links (the pieces joined are the text). */
export function KeyedText({ text, scope }: { readonly text: string; readonly scope: KeyScope }) {
  const pieces = keyPieces(text, (prefix) => knownPrefix(scope.names, prefix));
  return (
    <>
      {pieces.map((piece, index) =>
        piece.kind === 'text' ? (
          <Fragment key={index}>{piece.text}</Fragment>
        ) : (
          <KeyRef key={index} scope={scope} text={piece.text} prefix={piece.prefix} number={piece.number} />
        ),
      )}
    </>
  );
}

/** The marker of a key link in Markdown: the remark plugin writes it as the link's address, `Markdown` draws `KeyRef`. */
export const KEY_HREF = 'agent-work-key:';

interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}

/**
 * A remark plugin that turns each key of `scope` in a text node into a link node with `KEY_HREF` - never inside a
 * link, inline code or a code block, whose texts stay as they are.
 */
export function remarkKeys(scope: KeyScope) {
  const known = (prefix: string) => knownPrefix(scope.names, prefix);
  const walk = (node: MdNode): void => {
    if (node.children === undefined || node.type === 'link' || node.type === 'linkReference') return;
    node.children = node.children.flatMap((child): MdNode[] => {
      if (child.type !== 'text') {
        walk(child);
        return [child];
      }
      return keyPieces(child.value ?? '', known).map((piece) =>
        piece.kind === 'text'
          ? { type: 'text', value: piece.text }
          : { type: 'link', url: `${KEY_HREF}${piece.text}`, children: [{ type: 'text', value: piece.text }] },
      );
    });
  };
  return () => (tree: MdNode) => walk(tree);
}

/** The key of a `KEY_HREF` address, null for any other address. */
export function keyOfHref(href: string): { text: string; prefix: string; number: number } | null {
  if (!href.startsWith(KEY_HREF)) return null;
  const text = href.slice(KEY_HREF.length);
  const match = /^([A-Z][A-Z0-9]{0,9})-([0-9]{1,9})$/.exec(text);
  return match === null ? null : { text, prefix: match[1]!, number: Number(match[2]) };
}

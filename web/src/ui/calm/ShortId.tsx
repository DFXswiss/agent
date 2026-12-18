// A short ID where a page shows one (06-web.md section 12.3a: the monospace is for IDs, times and counts): its first
// eight characters in the monospace, quiet (`text-gray-600`, underlined only on hover), the whole ID in the tooltip, and
// a click or a tap copies the whole ID - the shared copy control (`CopyButton`), named "Copy the ID <id>" for screen
// readers, with the confirmation "ID copied" (or that it could not be copied) beside it in a polite live region for a
// moment. Where a page has a name for the thing, the name stays the page's (`NameWithId`); this is for an ID that is
// shown itself.
import '../../core/i18n/lazy/calm';
import { useI18n } from '../i18n';
import { CopyButton } from './CopyButton';
import { COPIED_MS } from './NameWithId';

/** How many characters of an ID are shown. */
export const SHORT_ID = 8;

const ID =
  '-my-3 inline-flex min-h-11 shrink-0 items-center rounded font-mono text-xs text-gray-600 hover:underline ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

export interface ShortIdProps {
  /** The whole ID: in the tooltip, and what a click copies. */
  readonly id: string;
  /** Writes text to the clipboard (default `navigator.clipboard.writeText`). */
  readonly copy?: (text: string) => Promise<void>;
  /** The test id of the control; its confirmation is `<testId>.status`. */
  readonly testId?: string;
  /** In the rows of a dense table: from `md` a target of 24 px inside its row (WCAG 2.5.8) instead of the 44 px that
   *  reach into the rows above and below; below `md` the 44 px stay. */
  readonly dense?: boolean;
}

/** The control in a dense table's row from `md` (`dense`). */
const DENSE = ' md:my-0 md:min-h-6';

/**
 * The ID as the control's name says it: the shown characters stay a word of their own (WCAG 2.5.3, the visible label
 * in the name; axe `label-content-name-mismatch`), so an ID that runs on after them without a separator (a key
 * fingerprint) is named with a space after them; a UUID already has its dash there.
 */
export const spokenId = (id: string): string =>
  /\w/.test(id.charAt(SHORT_ID)) ? `${id.slice(0, SHORT_ID)} ${id.slice(SHORT_ID)}` : id;

export function ShortId({ id, copy, testId = 'calm.id', dense = false }: ShortIdProps) {
  const { t } = useI18n();
  return (
    <span className="inline-flex min-w-0 items-center gap-2" data-testid={`${testId}.block`}>
      <CopyButton
        text={id}
        label={id.slice(0, SHORT_ID)}
        spoken={t('calm.copy-id.full', { id: spokenId(id) })}
        title={id}
        className={dense ? `${ID}${DENSE}` : ID}
        status={{ copied: t('calm.copy-id.copied'), failed: t('calm.copy-id.failed') }}
        resetMs={COPIED_MS}
        {...(copy !== undefined && { copy })}
        testId={testId}
      />
    </span>
  );
}

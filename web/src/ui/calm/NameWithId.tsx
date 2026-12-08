// A name instead of an ID (ADR-796): the name is what the page shows; the ID is never on the page and is handed out
// only on demand, by the control "Copy ID" – the shared copy control (`CopyButton`) as an icon with a full touch
// target, named for screen readers with the name it belongs to. The confirmation "ID copied" – or that it could not be
// copied – stands beside it in a polite live region and goes again after a moment.
import '../../core/i18n/lazy/calm';
import type { ReactNode } from 'react';
import { useI18n } from '../i18n';
import { CopyButton } from './CopyButton';

/** How long the confirmation stays. */
export const COPIED_MS = 3000;

export interface NameWithIdProps {
  /** The name as text: shown, and part of the control's accessible name. */
  readonly name: string;
  /** The ID the control copies. */
  readonly id: string;
  /** Shown instead of the plain name (a link to the thing, the name with a badge). */
  readonly children?: ReactNode;
  /** Writes text to the clipboard (default `navigator.clipboard.writeText`). */
  readonly copy?: (text: string) => Promise<void>;
  /** The test id of the block; the control is `calm.copy-id`, its confirmation `calm.copy-id.status`. */
  readonly testId?: string;
}

export function NameWithId({ name, id, children, copy, testId = 'calm.name' }: NameWithIdProps) {
  const { t } = useI18n();
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1" data-testid={testId}>
      <span className="min-w-0 break-words" data-testid={`${testId}.text`}>
        {children ?? name}
      </span>
      <CopyButton
        text={id}
        icon
        label={t('calm.copy-id.named', { name })}
        title={t('calm.copy-id')}
        status={{ copied: t('calm.copy-id.copied'), failed: t('calm.copy-id.failed') }}
        resetMs={COPIED_MS}
        {...(copy !== undefined && { copy })}
        testId="calm.copy-id"
      />
    </span>
  );
}

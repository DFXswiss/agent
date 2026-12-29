// One mailbox with its actions (KOR-74, ADR-099 section 9): name, the mark of the primary one (the mailbox of the
// automatic login), address, purpose and the workgroups it is released to; change, release, check and delete (asked
// once). A record that does not open is "not verifiable" with its code and the error catalog's text of it (ADR-082
// section 9.14: never used) and can only be deleted. The password is never shown. A mailbox with the provider's own
// sign-in (ADR-904 stage S2c) says so in words and can be released and deleted; it is signed in, and signed in again,
// only with the agent tool (no sign-in form here), whose full command with this mailbox's ID lies behind the shared
// copy control (calm pages C9/C11: no command in the open); it has no "Change" and no "Check", and it is never marked
// as the mailbox of the automatic login. Of the workgroups of its release it names the first ten; all of them are on a
// page of their own (`MailboxWorkgroupsScreen`). It is a row of the section's and of the list page's list.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import '../../../../core/i18n/lazy/calm';
import { addressWith } from '../../../../core/calm/query';
import { type Mailbox, removeMailbox } from '../../../../core/credentials/mailboxes';
import { requestErrorCode } from '../../../../core/requests/client';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { CopyButton } from '../../../calm/CopyButton';
import { Info } from '../../../calm/Info';
import { OVERVIEW_LIMIT } from '../../../calm/Overview';
import type { RowProps } from '../../../lists/WindowedList';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { MailboxCheck } from './MailboxCheck';
import { type Known, MailboxForm } from './MailboxForm';
import { WORKGROUPS_PATH } from './paths';
import { Release, useReleasable, WorkgroupName } from './Release';

type Open = 'none' | 'edit' | 'release' | 'check' | 'remove';

function Released({ id, wgs }: { readonly id: string; readonly wgs: readonly string[] }) {
  const { t } = useI18n();
  const releasable = useReleasable();
  if (wgs.length === 0) return <p data-testid="mbcard.released">{t('mailbox.released.none')}</p>;
  return (
    <div data-testid="mbcard.released">
      <p>{t('mailbox.released')}</p>
      <ul className="ml-4 list-disc">
        {wgs.slice(0, OVERVIEW_LIMIT).map((wg) => (
          <li key={wg} data-testid={`mbcard.released.${wg}`}>
            <WorkgroupName org={releasable.get(wg)} wg={wg} />
          </li>
        ))}
      </ul>
      {wgs.length > OVERVIEW_LIMIT && (
        <Link
          className="inline-flex min-h-11 items-center text-sm text-blue-800 underline"
          to={addressWith(WORKGROUPS_PATH, { mailbox: id })}
          data-testid="mbcard.released.show-all"
        >
          {t('calm.overview.show-all.more')}
        </Link>
      )}
    </div>
  );
}

/** A row of a list of mailboxes: the mailbox and what its card needs of the page. */
export interface MailboxRow {
  readonly mailbox: Mailbox;
  readonly known: Known;
  readonly onChanged: () => void;
  /** Tells whether a dialog of the card is open: the list page keeps such a card, and what was typed there. */
  readonly onOpen: (id: string, open: boolean) => void;
}

export const mailboxRowKey = (row: MailboxRow): string => row.mailbox.id;

export function MailboxCard({ item: { mailbox: item, known, onChanged, onOpen } }: RowProps<MailboxRow>) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const reason = useReason();
  const [open, setChosen] = useState<Open>('none');
  const setOpen = (to: Open) => {
    setChosen(to);
    onOpen(item.id, to !== 'none');
  };
  const [failure, setFailure] = useState<string | null>(null);
  const verified = item.status === 'verified';
  const provider = item.signIn === 'provider';
  const remove = async () => {
    setFailure(null);
    try {
      await removeMailbox(app.tasks, item.id);
      setOpen('none');
      onChanged();
    } catch (error) {
      setFailure(requestErrorCode(error));
    }
  };
  const action = (to: Open, testId: string, text: string) => (
    <button type="button" className={BUTTON} onClick={() => setOpen(to)} data-testid={testId}>
      {text}
    </button>
  );
  return (
    <article className="flex min-w-0 flex-col gap-2 py-2" data-testid={`mbcard.${item.id}`} data-name={item.name ?? ''}>
      <p className="font-semibold">{item.name ?? t('mailbox.unnamed')}</p>
      {item.primary && !provider && (
        <p className="self-start rounded bg-gray-100 px-2 text-sm" data-testid="mbcard.primary">
          {t('mailbox.primary')}
        </p>
      )}
      {verified ? (
        <>
          <p className="text-sm" data-testid="mbcard.email">
            {item.email}
          </p>
          {provider && (
            <div className="flex flex-wrap items-center gap-2 text-sm text-gray-700" data-testid="mbcard.provider">
              <p>{t('mailbox.provider')}</p>
              <CopyButton
                text={`agent-platform mailbox signin --id ${item.id}`}
                label={t('mailbox.provider.copy')}
                copiedLabel={t('mailbox.provider.copied')}
                testId="mbcard.provider.copy"
              />
              <Info topic={t('mailbox.provider.copy')} testId="mbcard.provider.info">
                {t('mailbox.provider.again')}
              </Info>
            </div>
          )}
          {item.purpose !== null && (
            <p className="text-sm text-gray-700" data-testid="mbcard.purpose">
              {item.purpose}
            </p>
          )}
          <Released id={item.id} wgs={item.wgs} />
        </>
      ) : (
        <p role="alert" data-testid="mbcard.unverifiable" data-code={item.code}>
          {t('mailbox.unverifiable', { reason: reason(String(item.code)) })} {error(String(item.code)).body}{' '}
          {error(String(item.code)).action}
        </p>
      )}
      {open === 'none' && (
        <div className="flex flex-wrap gap-2">
          {verified && !provider && action('edit', 'mbcard.edit', t('mailbox.edit'))}
          {verified && action('release', 'mbcard.release', t('mailbox.release'))}
          {verified && !provider && action('check', 'mbcard.check', t('mailbox.check'))}
          {action('remove', 'mbcard.remove', t('mailbox.remove'))}
        </div>
      )}
      {open === 'edit' && (
        <MailboxForm
          item={item}
          known={known}
          onSaved={() => {
            setOpen('none');
            onChanged();
          }}
          onClose={() => setOpen('none')}
        />
      )}
      {open === 'release' && (
        <>
          <Release item={item} onSaved={onChanged} />
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="mbcard.release.close">
            {t('mailbox.close')}
          </button>
        </>
      )}
      {open === 'check' && <MailboxCheck id={item.id} onClose={() => setOpen('none')} />}
      {open === 'remove' && (
        <div className="flex flex-col gap-2" role="alertdialog" data-testid="mbcard.confirm">
          <p>{t('mailbox.remove.confirm')}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={PRIMARY} onClick={() => void remove()} data-testid="mbcard.remove.yes">
              {t('mailbox.remove')}
            </button>
            <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="mbcard.remove.no">
              {t('mailbox.cancel')}
            </button>
          </div>
        </div>
      )}
      {failure !== null && (
        <p role="alert" data-testid="mbcard.failed" data-code={failure}>
          {t('mailbox.save-failed', { reason: reason(failure) })}
        </p>
      )}
    </article>
  );
}

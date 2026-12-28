// Settings section "Mailboxes" (KOR-74, ADR-099 section 9; rules E-04, E-31): the ten own mailboxes changed last, with
// a link to all of them (`MailboxesScreen`), each one the platform reads for sessions – name, address, purpose, the
// workgroups it is released to and the mark of the primary one (the mailbox of the automatic login) – with "Add a mailbox", change (the password is write-only), release to workgroups, check on a
// device and delete. Records are opened and sealed in the browser under the user's `CK` (`core/credentials/mailboxes`);
// the password never reaches this UI. Loaded on demand by `index.tsx`, so it is not part of the first load.
import { useState } from 'react';
import '../../../../core/i18n/lazy/mailbox';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import { PRIMARY } from '../credentials/DevicePicker';
import { LoadFailed } from './LoadFailed';
import { MailboxCard, mailboxRowKey } from './MailboxCard';
import { MailboxForm } from './MailboxForm';
import { MAILBOXES_PATH } from './paths';
import { useMailboxes } from './useMailboxes';

export function MailboxesSection() {
  const { t } = useI18n();
  const { list, known, items, reload } = useMailboxes(OVERVIEW_LIMIT);
  const [adding, setAdding] = useState(false);
  const empty = list.code === null && list.rows?.length === 0 && (
    <p data-testid="mailboxes.empty">{t('mailbox.empty')}</p>
  );
  return (
    <section className="flex flex-col gap-4" data-testid="mailboxes.section">
      {adding ? (
        <>
          <MailboxForm
            item={null}
            known={known}
            onSaved={() => {
              setAdding(false);
              reload();
            }}
            onClose={() => setAdding(false)}
          />
          {empty}
        </>
      ) : (
        // "Add a mailbox" with the line that there is none yet beside it, which wraps below it where the width ends
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <button type="button" className={PRIMARY} onClick={() => setAdding(true)} data-testid="mailboxes.add">
            {t('mailbox.add')}
          </button>
          {empty}
        </div>
      )}
      {list.rows === null && list.code === null && (
        <p aria-live="polite" data-testid="mailboxes.loading">
          {t('mailbox.loading')}
        </p>
      )}
      {list.code !== null && <LoadFailed code={list.code} onRetry={reload} />}
      {items.length > 0 && (
        <Overview total={list.total} more={list.more} allTo={MAILBOXES_PATH} testId="mailboxes.newest">
          <OverviewList
            items={items}
            getKey={mailboxRowKey}
            Row={MailboxCard}
            label={t('mailboxes.title')}
            testId="mailboxes.list"
          />
        </Overview>
      )}
    </section>
  );
}

export default MailboxesSection;

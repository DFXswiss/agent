// Every workgroup one mailbox is released to, the list page `/settings/connections/mailboxes/workgroups?mailbox=<id>`
// (06-web.md section 8.1): the release is sealed in the mailbox's record, so the browser opens that record and shows
// the names in the order of the release or by name, with a search over them.
import { useEffect, useMemo, useState } from 'react';
import '../../../../core/i18n/lazy/mailbox';
import { loadMailbox } from '../../../../core/credentials/mailboxes';
import { requestErrorCode } from '../../../../core/requests/client';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { asGiven, byText } from '../../../calm/orders';
import { useQueryParam } from '../../../calm/useQuery';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { useReleasable, useWorkgroupNames } from '../../ReleaseChoice';
import { LoadFailed } from './LoadFailed';
import { MAILBOXES_PATH } from './paths';

interface Item {
  readonly wg: string;
  readonly name: string;
}

const keyOf = (item: Item): string => item.wg;
const textOf = (item: Item): string => item.name;
/** Two builds of a row (one workgroup, `keyOf`) show the same while its name is the same. */
const sameItem = (a: Item, b: Item): boolean => a.name === b.name;

function WorkgroupRow({ item }: RowProps<Item>) {
  return <span className="min-w-0 break-words">{item.name}</span>;
}

const NONE: readonly string[] = [];

/** The answer to the read `key` names: the opened mailbox, or the code of the failure. */
interface Answer {
  readonly key: string;
  readonly mailbox: Awaited<ReturnType<typeof loadMailbox>> | null;
  readonly code: string | null;
}

export function MailboxWorkgroupsScreen() {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const sorts = useMemo(
    (): readonly SortDef<Item>[] => [
      { id: 'release', label: t('mailbox.release.sort'), compare: asGiven },
      { id: 'name', label: t('calm.list.sort.name'), compare: byText(textOf, locale) },
    ],
    [t, locale],
  );
  const [id] = useQueryParam('mailbox');
  const [turn, setTurn] = useState(0);
  const [held, setHeld] = useState<Answer | null>(null);
  const key = `${id} ${turn}`;
  useEffect(() => {
    let live = true;
    loadMailbox(app.tasks, id).then(
      (mailbox) => live && setHeld({ key, mailbox, code: null }),
      (error: unknown) => live && setHeld({ key, mailbox: null, code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, id, key]);
  const answer = held?.key === key ? held : null;
  const mailbox = answer?.mailbox ?? null;
  const code = answer?.code ?? null;
  const wgs = mailbox?.wgs ?? NONE;
  const releasable = useReleasable();
  const nameOf = useWorkgroupNames(
    wgs,
    (wg) => releasable.get(wg),
    (workgroup, org) => t('mailbox.workgroup', { workgroup, org }),
  );
  return (
    <FullListPage<Item>
      listId="settings.mailboxes.workgroups"
      title={t('mailbox.release.label')}
      back={{ to: MAILBOXES_PATH, label: t('mailboxes.title') }}
      {...(code !== null && { intro: <LoadFailed code={code} onRetry={() => setTurn((value) => value + 1)} /> })}
      {...(mailbox !== null && { intro: <p>{mailbox.name ?? t('mailbox.unnamed')}</p> })}
      items={wgs.map((wg): Item => ({ wg, name: nameOf(wg) }))}
      getKey={keyOf}
      Row={WorkgroupRow}
      same={sameItem}
      text={textOf}
      sorts={sorts}
      ready={mailbox !== null}
      empty={
        mailbox !== null ? (
          <p data-testid="mailboxes.workgroups.empty">{t('mailbox.released.none')}</p>
        ) : (
          code === null && <p data-testid="mailboxes.loading">{t('app.loading')}</p>
        )
      }
      testId="mailboxes.workgroups"
    />
  );
}

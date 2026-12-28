// Every workgroup that may use one item of the agent vault, the list page
// `/settings/connections/vault/workgroups?item=<id>` (06-web.md section 8.5): the workgroups of the item's policy by
// name, in the policy's order, with a search over them.
import { useEffect, useState } from 'react';
import '../../../../core/i18n/lazy/vault-view';
import { requestErrorCode } from '../../../../core/requests/client';
import { readVaultItem, type VaultEntry } from '../../../../core/vault/items';
import { FullListPage } from '../../../calm/FullListPage';
import { useQueryParam } from '../../../calm/useQuery';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { useWorkgroupNames } from '../../ReleaseChoice';
import { BUTTON } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { ALL_PATH } from './paths';
import { useOrgOf, useWorkgroupTexts } from './VaultPolicy';

interface Item {
  readonly wg: string;
  readonly name: string;
}

const keyOf = (item: Item): string => item.wg;
const textOf = (item: Item): string => item.name;
const sameItem = (a: Item, b: Item): boolean => a.wg === b.wg && a.name === b.name;

function WorkgroupRow({ item }: RowProps<Item>) {
  return <span className="min-w-0 break-words">{item.name}</span>;
}

const NONE: readonly string[] = [];

/** The answer to the read `key` names: the item, or the code of the failure. */
interface Answer {
  readonly key: string;
  readonly entry: VaultEntry | null;
  readonly code: string | null;
}

export function VaultWorkgroupsScreen() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [id] = useQueryParam('item');
  const [turn, setTurn] = useState(0);
  const [held, setHeld] = useState<Answer | null>(null);
  const key = `${id} ${turn}`;
  useEffect(() => {
    let live = true;
    readVaultItem(app.tasks, id).then(
      (entry) => live && setHeld({ key, entry, code: null }),
      (error: unknown) => live && setHeld({ key, entry: null, code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, id, key]);
  const answer = held?.key === key ? held : null;
  const entry = answer?.entry ?? null;
  const code = answer?.code ?? null;
  const name = entry?.name ?? null;
  const wgs = entry?.meta.policy.wgs ?? NONE;
  const orgOf = useOrgOf({ org: entry?.meta.org ?? null });
  const texts = useWorkgroupTexts();
  const nameOf = useWorkgroupNames(wgs, orgOf, texts.format, texts.unknown);
  return (
    <FullListPage<Item>
      listId="settings.vault.workgroups"
      title={t('vault-view.policy.wgs.label')}
      back={{ to: ALL_PATH, label: t('vault.title') }}
      {...(code !== null && {
        intro: (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <p role="alert" data-testid="vault.failed" data-code={code}>
              {t('vault-view.load-failed', { reason: reason(code) })}
            </p>
            <button
              type="button"
              className={BUTTON}
              onClick={() => setTurn((value) => value + 1)}
              data-testid="vault.retry"
            >
              {t('vault-view.retry')}
            </button>
          </div>
        ),
      })}
      {...(name !== null && { intro: <p>{name}</p> })}
      items={wgs.map((wg): Item => ({ wg, name: nameOf(wg) }))}
      getKey={keyOf}
      Row={WorkgroupRow}
      same={sameItem}
      text={textOf}
      ready={entry !== null}
      empty={
        entry !== null ? (
          <p data-testid="vault.workgroups.empty">{t('vault-view.policy.nowhere')}</p>
        ) : (
          code === null && <p data-testid="vault.items-loading">{t('vault-view.loading')}</p>
        )
      }
      testId="vault.workgroups"
    />
  );
}

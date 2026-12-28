// Every workgroup that may use one item of the agent vault, the list page
// `/settings/connections/vault/workgroups?item=<id>` (06-web.md section 8.5): the workgroups of the item's policy by
// name, in the policy's order or by name, with a search over them. The policy is the hub's, so an item that does not open
// has its workgroups as well, below "not verifiable" with its code. The way back leads to the item's collection, or to the
// vault's page while the item is not known.
import { useEffect, useMemo, useState } from 'react';
import '../../../../core/i18n/lazy/vault-view';
import { requestErrorCode } from '../../../../core/requests/client';
import { readVaultItem, type VaultEntry } from '../../../../core/vault/items';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { useQueryParam } from '../../../calm/useQuery';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { useWorkgroupNames } from '../../ReleaseChoice';
import { BUTTON } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { ALL_PATH, collectionPath } from './paths';
import { Unverifiable } from './Unverifiable';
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

/** The answer to the read of the item `id`: the item, or the code of the failure. */
interface Answer {
  readonly id: string;
  readonly entry: VaultEntry | null;
  readonly code: string | null;
}

/** The item `id`. One that did not open is read again once the store holds more of its organization than the read
 *  began with: its log and its keys may come after the page. */
function useItem(id: string) {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  const [held, setHeld] = useState<Answer | null>(null);
  useEffect(() => {
    let live = true;
    let stop: () => void = () => undefined;
    const read = () => {
      const { byId } = app.store.getState().orgs;
      readVaultItem(app.tasks, id).then(
        (entry) => {
          if (!live) return;
          setHeld({ id, entry, code: null });
          const { org } = entry.meta;
          if (entry.status !== 'unverifiable' || org === null) return;
          const again = () => {
            if (app.store.getState().orgs.byId[org] === byId[org]) return;
            stop();
            read();
          };
          stop = app.store.subscribe(again);
          again();
        },
        (error: unknown) => live && setHeld({ id, entry: null, code: requestErrorCode(error) }),
      );
    };
    read();
    return () => {
      live = false;
      stop();
    };
  }, [app, id, turn]);
  const answer = held?.id === id ? held : null;
  const retry = () => {
    setHeld(null);
    setTurn((value) => value + 1);
  };
  return { entry: answer?.entry ?? null, code: answer?.code ?? null, retry };
}

export function VaultWorkgroupsScreen() {
  const { t, locale } = useI18n();
  const reason = useReason();
  const [id] = useQueryParam('item');
  const { entry, code, retry } = useItem(id);
  const wgs = entry?.meta.policy.wgs ?? NONE;
  const orgOf = useOrgOf({ org: entry?.meta.org ?? null });
  const texts = useWorkgroupTexts();
  const nameOf = useWorkgroupNames(wgs, orgOf, texts.format, texts.unknown);
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      { id: 'policy', label: t('vault-view.policy.sort.policy'), compare: () => 0 },
      {
        id: 'name',
        label: t('vault-view.policy.sort.name'),
        compare: (a, b) => a.name.localeCompare(b.name, locale),
      },
    ],
    [t, locale],
  );
  return (
    <FullListPage<Item>
      listId="settings.vault.workgroups"
      title={t('vault-view.policy.wgs.label')}
      back={{ to: entry === null ? ALL_PATH : collectionPath(entry.meta), label: t('vault.title') }}
      {...(code !== null && {
        intro: (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <p role="alert" data-testid="vault.failed" data-code={code}>
              {t('vault-view.load-failed', { reason: reason(code) })}
            </p>
            <button type="button" className={BUTTON} onClick={retry} data-testid="vault.retry">
              {t('vault-view.retry')}
            </button>
          </div>
        ),
      })}
      {...(entry !== null && {
        intro: (
          <>
            <p>{entry.name ?? t('vault-view.unverifiable.name')}</p>
            {entry.status === 'unverifiable' && <Unverifiable code={String(entry.code)} />}
          </>
        ),
      })}
      items={wgs.map((wg): Item => ({ wg, name: nameOf(wg) }))}
      getKey={keyOf}
      Row={WorkgroupRow}
      same={sameItem}
      text={textOf}
      sorts={sorts}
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

// An act on GitHub an agent of the person asks for, whole, before the person confirms it (ADR-3819): what it does, in
// which repository, on which pull request with its head, its base and its ID at GitHub, how it merges, every
// condition it passes over and the GitHub account that writes it. The request the person's browser signs holds the
// act; the account and the conditions are bound by the hub, which counts the confirmation for that one request alone.
import type { AskedAct } from '../../core/personacts/acts';
import { useI18n } from '../i18n';
import type { PlacePages } from '../lists/PlacePages';
import { ActingAccount, actName, Conditions } from './words';

/** `pages`: the conditions passed over, ten at a time (`usePlacePages`); "Confirm" waits for the last. */
export function AskedActView({ asked, pages }: { readonly asked: AskedAct; readonly pages: PlacePages }) {
  const { t } = useI18n();
  const { order, over, node } = asked;
  const lines: readonly (readonly [string, string])[] =
    order.act === 'rerun'
      ? [['run', String(order.run_id)]]
      : order.act === 'dispatch'
        ? [
            ['workflow', order.workflow],
            ['branch', order.branch],
          ]
        : [
            ['pull', String(order.number)],
            ['base', order.base],
            ['head', order.head_sha],
            ...(node === null ? [] : [['node', node] as const]),
            ...(order.method === undefined ? [] : [['method', t(`acts.method.${order.method}`)] as const]),
          ];
  const shown = [['act', t(`acts.do.${actName(order)}`)], ['repo', order.repo], ...lines] as const;
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="confirmations.act">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        {shown.map(([name, value]) => (
          <div key={name} className="contents" data-field={name}>
            <dt className="text-gray-700">{t(`acts.asked.${name}`)}</dt>
            <dd className="break-all font-medium text-gray-900">{value}</dd>
          </div>
        ))}
      </dl>
      <ActingAccount id={asked.account} />
      {over.length > 0 && <Conditions shown={pages} confirms testId="confirmations.act.conditions" />}
      <p className="m-0 text-sm text-gray-700">{t(over.length > 0 ? 'acts.logged' : 'acts.named')}</p>
    </div>
  );
}

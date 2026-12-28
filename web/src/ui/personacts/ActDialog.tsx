// The confirmation of one act of a person on GitHub (ADR-3726): the target with its head, the base the order pins, every
// condition the person passes over, for a merge its method, and one button that says "despite open conditions". The click
// is the explicit, recorded act, as GitHub asks an administrator for one. What GitHub does not promise is said before it
// (`limitOf`). When more is open than the list showed (`conditions_changed`), the dialog shows the present list and asks
// again. Of a longer list ten conditions are shown at a time, and the button stays off until the person opened every page
// of it (`usePlacePages`), so nothing is passed over unseen. The dialog holds the order it was opened with: a page that
// reads another base meanwhile changes neither what it shows nor what is signed, and the hub refuses the order then
// (`base_mismatch`). A merge method that a rule of the base excludes is a condition of that method alone (`METHOD_RULED`).
import { useState } from 'react';
import { mergeErrorReason } from '../../core/merges/api';
import { isReleaseBase } from '../../core/merges/model';
import {
  allowedMethods,
  type Method,
  METHOD_RULED,
  METHODS,
  openConditions,
  orderAct,
  type Order,
  type PersonAct,
} from '../../core/personacts/acts';
import { requestErrorCode } from '../../core/requests/client';
import { useI18n } from '../i18n';
import { ActionDialog, FIELD, LABEL } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { usePlacePages } from '../lists/PlacePages';
import { actName, ActingAccount, Conditions, refusalText } from './words';

/** The label of the button of an act that passes `count` conditions over. */
export function useActLabel(): (act: string, count: number) => string {
  const { t } = useI18n();
  return (act, count) => {
    const name = t(`acts.do.${act}`);
    return count === 0 ? name : t('acts.despite', { act: name, count: String(count) });
  };
}

/** What a person asked for: the order with the conditions the page showed. */
export interface Asked {
  readonly order: Order;
  readonly conditions: readonly string[];
  /** What the act is about, in words (the pull request with its head, a run, a branch). */
  readonly target: string;
  /** The pull request's node ID as the page showed it (`acts.ts`). */
  readonly node?: string | null;
  /** The merge methods GitHub allows and the one the hub proposes, where the hub knows them. */
  readonly methods?: readonly Method[] | null;
  readonly method?: Method | null;
  /** The methods a rule of the base excludes, as far as the hub knows. */
  readonly ruled?: readonly Method[];
  /** The number of the GitHub account the page named. */
  readonly account: number | null;
}

/** What GitHub does not promise of the act: it pins the head of a merge and an approval only, and a draft stays ready
 *  when its merge is refused. */
const limitOf = (act: string, conditions: readonly string[]): 'draft' | 'head' | null => {
  if (act === 'merge') return conditions.includes('draft') ? 'draft' : null;
  return ['ready', 'close', 'reopen'].includes(act) ? 'head' : null;
};

export function ActDialog({
  org,
  asked,
  onDone,
  onClose,
}: {
  readonly org: string;
  readonly asked: Asked;
  readonly onDone: (made: PersonAct) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const label = useActLabel();
  const { order, target } = asked;
  const [held, setHeld] = useState(asked.conditions);
  const [ruled, setRuled] = useState(asked.ruled ?? []);
  const [refused, setRefused] = useState('');
  const usual = order.act === 'merge' && isReleaseBase(order.base) ? 'merge' : 'squash';
  const [methods, setMethods] = useState(asked.methods ?? METHODS);
  const [method, setMethod] = useState<Method>(asked.method ?? usual);
  const [made, setMade] = useState<PersonAct | null>(null);
  const conditions = order.act === 'merge' && ruled.includes(method) ? [...held, METHOD_RULED] : held;
  const shown = usePlacePages(conditions);
  const limit = limitOf(order.act, conditions);
  const run = async () => {
    try {
      const wanted = order.act === 'merge' ? { ...order, method } : order;
      setMade(await orderAct(app.tasks, org, wanted, conditions, asked));
    } catch (caught) {
      const open = openConditions(caught);
      const allowed = allowedMethods(caught);
      const code = requestErrorCode(caught);
      const reason = code === 'no_device' ? code : mergeErrorReason(caught);
      setRefused(reason === null ? error(code).title : refusalText(t, reason));
      if (open !== null) {
        setHeld(open.filter((item) => item !== METHOD_RULED));
        const others = ruled.filter((item) => item !== method);
        setRuled(open.includes(METHOD_RULED) ? [...others, method] : others);
      }
      if (allowed !== null) {
        setRefused(t('acts.refused.method', { methods: allowed.map((item) => t(`acts.method.${item}`)).join(', ') }));
        setMethods(allowed);
        setMethod(allowed[0]!);
      }
      throw caught;
    }
  };
  return (
    <ActionDialog
      title={t(`acts.do.${actName(order)}`)}
      testId="acts.dialog"
      confirmLabel={label(actName(order), conditions.length)}
      danger={conditions.length > 0}
      ready={shown.all}
      run={run}
      onDone={() => onDone(made!)}
      onClose={onClose}
      errorText={() => <p className="m-0">{refused}</p>}
    >
      <p className="m-0 text-sm [overflow-wrap:anywhere]" data-testid="acts.dialog.target">
        {target}
      </p>
      {'base' in order && (
        <p className="m-0 text-sm [overflow-wrap:anywhere]" data-testid="acts.dialog.base">
          <span className="text-gray-700">{t('acts.asked.base')}</span> <strong>{order.base}</strong>
        </p>
      )}
      <ActingAccount id={asked.account} />
      {conditions.length > 0 && <Conditions shown={shown} confirms testId="acts.dialog.conditions" />}
      {order.act === 'merge' && (
        <label className={LABEL}>
          {t('acts.method')}
          <select
            className={FIELD}
            value={method}
            onChange={(event) => setMethod(event.target.value as Method)}
            data-testid="acts.dialog.method"
          >
            {methods.map((item) => (
              <option key={item} value={item}>
                {t(`acts.method.${item}`)}
              </option>
            ))}
          </select>
        </label>
      )}
      {limit !== null && (
        <p className="m-0 text-sm text-gray-700" data-testid="acts.dialog.limit">
          {t(`acts.limit.${limit}`)}
        </p>
      )}
      <p className="m-0 text-sm text-gray-700" data-testid="acts.dialog.logged">
        {t(conditions.length > 0 ? 'acts.logged' : 'acts.named')}
      </p>
    </ActionDialog>
  );
}

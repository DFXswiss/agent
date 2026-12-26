// The booking of a dedicated Mac by the workgroup (ADR-1106; `core/wg-settings/macBooking.ts`), only while the hub has
// `mac_booking` on. Every reader sees the live booking: its state, the agent that holds the Mac, since when it is booked,
// when the minimum period ends and when the booking ends, the minimum charge and the price of a Mac hour - every figure
// and whether the booking can be ended now as the hub answered it (KONZEPT E-58). An agent is named by its task's
// number; its session ID is never shown, only handed out by "Copy ID" (`NameWithId`, ADR-796). The writers of the
// workgroup book a Mac for one of its agents (at least the minimum period, at most a week), give the booked Mac to
// another agent at any time (the primary action of the shared `ActionGroup`), and end the booking once the hub allows it
// - the destructive action of that group, set apart in red and confirmed in a dialog (`ActionDialog`); a booking that
// still waits for its box is cancelled the same way (the hub voids it, nothing is charged). The agent tool's
// `wg mac-booking` reads and changes the same booking.
import { useEffect, useId, useState } from 'react';
import { formatUsd } from '../../../core/billing/billing';
import { requestErrorCode } from '../../../core/requests/client';
import {
  type MacAgent,
  type MacBookingView,
  assignMac,
  bookMac,
  endMacBooking,
  loadMacBooking,
  macBookingOn,
  refusalReason,
} from '../../../core/wg-settings/macBooking';
import { ActionGroup } from '../../calm/ActionGroup';
import { NameWithId } from '../../calm/NameWithId';
import { TimeLabel } from '../../calm/TimeLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { ActionDialog, BUTTON as KIT_BUTTON } from '../members/ActionDialog';
import '../../../core/i18n/lazy/wg-settings';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_FIELD } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';

const BUTTON = `${KIT_BUTTON} self-start`;
const REFUSALS: readonly string[] = ['exists', 'no_mac', 'other_device', 'booking_pending', 'minimum_not_passed'];

interface SectionProps {
  readonly wg: string;
  readonly writer: boolean;
}

/** The section, only while the hub has `mac_booking` on (off: nothing is read and nothing shown). */
export function MacBookingSection(props: SectionProps) {
  const { app } = useAppEnv();
  const on = useStore(macBookingOn, app.store);
  return on ? <Section {...props} /> : null;
}

/** The text of each agent: its task's number (the same task twice is told apart by its place in the list). */
function useAgentNames(agents: readonly MacAgent[]): (item: MacAgent) => string {
  const { t } = useI18n();
  const base = (item: MacAgent) => {
    const task = item.taskNumber === null ? t('wg-settings.mac.agent.unnumbered') : `#${item.taskNumber}`;
    return t(item.subagent ? 'wg-settings.mac.agent.subagent' : 'wg-settings.mac.agent', { task });
  };
  const seen = new Map<string, number>();
  const names = new Map<string, string>();
  for (const item of agents) {
    const text = base(item);
    const count = (seen.get(text) ?? 0) + 1;
    seen.set(text, count);
    names.set(item.sessionId, count === 1 ? text : t('wg-settings.mac.agent.nth', { name: text, n: count }));
  }
  // every caller names an agent of the same list (`view.agents` of this render), so each one has its text
  return (item) => names.get(item.sessionId)!;
}

function Section({ wg, writer }: SectionProps) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const id = useId();
  const [view, setView] = useState<MacBookingView | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [agent, setAgent] = useState('');
  const [hours, setHours] = useState('');
  const [holder, setHolder] = useState('');
  const [ending, setEnding] = useState(false);
  const name = useAgentNames(view?.agents ?? []);

  const load = () =>
    loadMacBooking(app.tasks, wg).then(
      (found) => setView(found),
      (caught: unknown) => setFailed(requestErrorCode(caught)),
    );
  useEffect(() => {
    let live = true;
    loadMacBooking(app.tasks, wg).then(
      (found) => live && setView(found),
      (caught: unknown) => live && setFailed(requestErrorCode(caught)),
    );
    return () => {
      live = false;
    };
  }, [app, wg]);

  const act = async (action: () => Promise<MacBookingView>) => {
    setBusy(true);
    setFailed(null);
    try {
      setView(await action());
    } catch (caught) {
      const reason = refusalReason(caught);
      setFailed(reason !== null && REFUSALS.includes(reason) ? `mac.${reason}` : requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };

  // the kit's relative time, the exact one on demand (`TimeLabel`); in a sentence of the catalog `TimeSentence`
  const time = (value: string, testId: string) => (
    <TimeLabel at={Date.parse(value)} now={app.tasks.now()} testId={testId} />
  );
  const timeIn = (value: string, testId: string, text: (at: string) => string, exact = false) => (
    <TimeSentence
      text={text}
      at={Date.parse(value)}
      now={app.tasks.now()}
      testId={testId}
      {...(exact && { variant: 'exact' as const })}
    />
  );
  const usd = (micro: number | null) => (micro === null ? t('wg-settings.mac.no-price') : formatUsd(micro, locale));
  const message = (code: string) => (code.startsWith('mac.') ? t(`wg-settings.${code}`) : error(code).title);

  const booking = view?.booking ?? null;
  // a booking that waits for its box is cancelled, not ended: the hub voids it and charges nothing (`canEnd` says when)
  const cancel = booking?.state === 'pending';
  const current = booking?.holders.find((item) => item.unassignedAt === null) ?? null;
  const held = current === null ? undefined : view?.agents.find((item) => item.sessionId === current.sessionId);
  const takers = view?.agents.filter((item) => item.takesMac) ?? [];
  const others = takers.filter((item) => item.sessionId !== current?.sessionId);
  // A choice counts only while its agent is still in the hub's current list: after a refresh dropped it, the form shows
  // and sends the first agent (booking) or no agent (move), never the session that left the list.
  const listed = (list: readonly MacAgent[], chosen: string) => list.some((item) => item.sessionId === chosen);
  const bookAgent = listed(takers, agent) ? agent : (takers[0]?.sessionId ?? '');
  const moveAgent = listed(others, holder) ? holder : '';
  const wanted = Number(hours === '' ? view?.hours.minimum : hours);
  const hoursValid =
    view !== null && Number.isInteger(wanted) && wanted >= view.hours.minimum && wanted <= view.hours.maximum;

  return (
    <section className={CARD_SECTION} data-testid="wg-settings.mac" aria-labelledby={`${id}-title`}>
      <InfoRow
        info={
          <Info topic={t('wg-settings.mac.title')} testId="wg-settings.mac.info">
            {t('wg-settings.mac.intro')}
          </Info>
        }
      >
        <h2 id={`${id}-title`} className={CARD_TITLE}>
          {t('wg-settings.mac.title')}
        </h2>
      </InfoRow>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.mac.failed">
          {message(failed)}
        </p>
      )}
      {view !== null && booking === null && (
        <>
          <p data-testid="wg-settings.mac.none">{t('wg-settings.mac.none')}</p>
          <p className="text-sm text-gray-700" data-testid="wg-settings.mac.prices">
            {t('wg-settings.mac.prices', {
              hours: view.hours.minimum,
              minimum: usd(view.minimumChargeMicroUsd),
              hour: usd(view.macHourMicroUsd),
            })}
          </p>
          {writer && takers.length === 0 && (
            <p className="text-sm text-gray-700" data-testid="wg-settings.mac.no-agent">
              {t('wg-settings.mac.no-agent')}
            </p>
          )}
          {writer && takers.length > 0 && (
            <form
              className={CARD_FORM}
              onSubmit={(event) => {
                event.preventDefault();
                if (bookAgent !== '' && hoursValid) void act(() => bookMac(app.tasks, wg, bookAgent, wanted));
              }}
            >
              <label htmlFor={`${id}-agent`} className="font-medium">
                {t('wg-settings.mac.book.agent')}
              </label>
              <select
                id={`${id}-agent`}
                className={FORM_FIELD}
                value={bookAgent}
                disabled={busy}
                onChange={(event) => setAgent(event.target.value)}
                data-testid="wg-settings.mac.book.agent"
              >
                {takers.map((item) => (
                  <option key={item.sessionId} value={item.sessionId}>
                    {name(item)}
                  </option>
                ))}
              </select>
              <label htmlFor={`${id}-hours`} className="font-medium">
                {t('wg-settings.mac.book.hours', { minimum: view.hours.minimum, maximum: view.hours.maximum })}
              </label>
              <input
                id={`${id}-hours`}
                type="number"
                inputMode="numeric"
                className={FORM_FIELD}
                min={view.hours.minimum}
                max={view.hours.maximum}
                step={1}
                value={hours === '' ? String(view.hours.minimum) : hours}
                disabled={busy}
                onChange={(event) => setHours(event.target.value)}
                aria-invalid={!hoursValid}
                data-testid="wg-settings.mac.book.hours"
              />
              <button
                type="submit"
                className={BUTTON}
                disabled={busy || !hoursValid}
                data-testid="wg-settings.mac.book"
              >
                {t('wg-settings.mac.book')}
              </button>
            </form>
          )}
        </>
      )}
      {view !== null && booking !== null && (
        <>
          <p data-testid="wg-settings.mac.state" data-state={booking.state}>
            {booking.state === 'pending' ? t('wg-settings.mac.pending') : t('wg-settings.mac.active')}
          </p>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt>{t('wg-settings.mac.holder')}</dt>
            <dd data-testid="wg-settings.mac.holder">
              {current === null ? (
                t('wg-settings.mac.holder.none')
              ) : (
                <NameWithId
                  name={held === undefined ? t('wg-settings.mac.holder.gone') : name(held)}
                  id={current.sessionId}
                  testId="wg-settings.mac.holder.name"
                />
              )}
            </dd>
            <dt>{t('wg-settings.mac.booked')}</dt>
            <dd data-testid="wg-settings.mac.booked">
              {time(booking.startedAt ?? booking.createdAt, 'wg-settings.mac.booked.time')}
            </dd>
            <dt>{t('wg-settings.mac.minimum-until')}</dt>
            <dd data-testid="wg-settings.mac.minimum-until">
              {timeIn(booking.minimumUntil, 'wg-settings.mac.minimum-until.time', (at) =>
                t('wg-settings.mac.minimum-until.value', { time: at, hours: booking.minimumHours }),
              )}
            </dd>
            <dt>{t('wg-settings.mac.ends')}</dt>
            <dd data-testid="wg-settings.mac.ends">{time(booking.endsAt, 'wg-settings.mac.ends.time')}</dd>
            <dt>{t('wg-settings.mac.minimum-charge')}</dt>
            <dd data-testid="wg-settings.mac.minimum-charge">
              {booking.minimumCharged || booking.state === 'pending'
                ? usd(view.minimumChargeMicroUsd)
                : t('wg-settings.mac.not-charged')}
            </dd>
            <dt>{t('wg-settings.mac.hour')}</dt>
            <dd data-testid="wg-settings.mac.hour">{usd(view.macHourMicroUsd)}</dd>
          </dl>
          {writer && (
            <>
              <label htmlFor={`${id}-holder`} className="font-medium">
                {t('wg-settings.mac.assign.agent')}
              </label>
              <select
                id={`${id}-holder`}
                className={FORM_FIELD}
                value={moveAgent}
                disabled={busy}
                onChange={(event) => setHolder(event.target.value)}
                data-testid="wg-settings.mac.assign.agent"
              >
                <option value="">{t('wg-settings.mac.assign.choose')}</option>
                {others.map((item) => (
                  <option key={item.sessionId} value={item.sessionId}>
                    {name(item)}
                  </option>
                ))}
              </select>
              <ActionGroup
                testId="wg-settings.mac.actions"
                label={t('wg-settings.mac.actions')}
                primary={{
                  id: 'assign',
                  label: t('wg-settings.mac.assign'),
                  disabled: busy || moveAgent === '',
                  testId: 'wg-settings.mac.assign',
                  onSelect: () =>
                    void act(async () => {
                      const found = await assignMac(app.tasks, wg, booking.bookingId, moveAgent);
                      setHolder('');
                      return found;
                    }),
                }}
                destructive={[
                  {
                    id: 'end',
                    label: cancel ? t('wg-settings.mac.cancel') : t('wg-settings.mac.end'),
                    disabled: busy || !view.canEnd,
                    testId: 'wg-settings.mac.end',
                    onSelect: () => setEnding(true),
                  },
                ]}
              />
              {!view.canEnd && (
                <p className="text-sm text-gray-700" data-testid="wg-settings.mac.end.hint">
                  {cancel
                    ? t('wg-settings.mac.cancel.hint')
                    : timeIn(
                        booking.minimumUntil,
                        'wg-settings.mac.end.hint.time',
                        (at) => t('wg-settings.mac.end.hint', { time: at }),
                        true,
                      )}
                </p>
              )}
              {ending && (
                <ActionDialog
                  title={cancel ? t('wg-settings.mac.cancel.title') : t('wg-settings.mac.end.title')}
                  testId="wg-settings.mac.end.dialog"
                  confirmLabel={cancel ? t('wg-settings.mac.cancel') : t('wg-settings.mac.end')}
                  danger
                  run={async () => {
                    await endMacBooking(app.tasks, wg, booking.bookingId);
                    await load();
                  }}
                  onDone={() => setEnding(false)}
                  onClose={() => setEnding(false)}
                >
                  <p data-testid="wg-settings.mac.end.text">
                    {cancel
                      ? t('wg-settings.mac.cancel.confirm')
                      : timeIn(
                          booking.endsAt,
                          'wg-settings.mac.end.text.time',
                          (at) => t('wg-settings.mac.end.confirm', { time: at }),
                          true,
                        )}
                  </p>
                </ActionDialog>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

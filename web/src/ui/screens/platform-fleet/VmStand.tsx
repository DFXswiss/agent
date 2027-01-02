// What keeps a VM on its device and what it costs there (`VmStandValues`, in the values of an agent or reserve VM), and
// the golden images of a device with the VMs that keep each (`Goldens`, in the values of the device), as the hub serves
// them (`core/platform/vm-stand.ts`, contracts/changes/VM-STAND.md). Both stand in a closed section, so the page stays
// as high as it was.
import '../../../core/i18n/lazy/device-card';
import '../../../core/i18n/lazy/platform-fleet';
import { useId } from 'react';
import type { DeviceGoldens, GoldenState, VmStand } from '../../../core/platform/vm-stand';
import { Info } from '../../calm/Info';
import { NameWithId } from '../../calm/NameWithId';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { Metric, orNone } from '../monitoring/parts';
import { useUnits } from '../monitoring/units';

/** The VMs a golden names on the page; the number of all of them stands beside them. */
const KEPT_SHOWN = 3;

const GOLDEN_TONE: Readonly<Record<GoldenState, Tone>> = { building: 'busy', ready: 'good', retired: 'neutral' };

/** The values of `stand` beside the others of a VM. */
export function VmStandValues({ stand }: { readonly stand: VmStand }) {
  const { t } = useI18n();
  const units = useUnits();
  return (
    <>
      <Metric label={t('platform-fleet.vm.sessions')} testId="platform-fleet.vm.sessions">
        {stand.sessions.length === 0
          ? t('platform-fleet.vm.none')
          : stand.sessions.map(([state, count]) => `${t(`task.state.${state}`)}: ${units.number(count)}`).join(' · ')}
      </Metric>
      <Metric label={t('platform-fleet.vm.golden')} testId="platform-fleet.vm.golden">
        <span className="[overflow-wrap:anywhere]">{stand.golden_version}</span>
      </Metric>
      <Metric label={t('platform-fleet.vm.disk-used')} testId="platform-fleet.vm.disk-used">
        {orNone(stand.disk_used_bytes, units.bytes)}
      </Metric>
      {stand.stopped_at !== null && (
        <Metric label={t('platform-fleet.vm.stopped-at')} testId="platform-fleet.vm.stopped-at">
          <TimeLabel at={Date.parse(stand.stopped_at)} testId="platform-fleet.vm.stopped-at.time" />
        </Metric>
      )}
      {stand.holds.length > 0 && (
        <Metric label={t('platform-fleet.vm.holds')} testId="platform-fleet.vm.holds">
          {stand.holds.map((hold) => (
            <span key={hold.reason} className="block" data-testid="platform-fleet.vm.hold" data-reason={hold.reason}>
              {t(`device-card.storage.reason.${hold.reason}`)}: {units.number(hold.count)} ·{' '}
              {t('device-card.storage.since')}{' '}
              <TimeLabel at={Date.parse(hold.since)} testId="platform-fleet.vm.hold.since" />
            </span>
          ))}
        </Metric>
      )}
    </>
  );
}

/** The golden images on the device; nothing while it reported none. */
export function Goldens({ goldens }: { readonly goldens: DeviceGoldens | null | undefined }) {
  const { t } = useI18n();
  const units = useUnits();
  const headingId = useId();
  if (goldens === null || goldens === undefined) return null;
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      aria-labelledby={headingId}
      data-testid="platform-fleet.device.goldens"
    >
      <div className="flex min-w-0 items-center gap-x-2">
        <h3 id={headingId} className="text-sm font-semibold">
          {t('platform-fleet.goldens.title')}
        </h3>
        <Info topic={t('platform-fleet.goldens.title')} testId="platform-fleet.device.goldens.info">
          {t('platform-fleet.goldens.info')}
        </Info>
      </div>
      {goldens.items.length === 0 ? (
        <p className="text-sm text-gray-600" data-testid="platform-fleet.device.goldens.none">
          {t('platform-fleet.goldens.none')}
        </p>
      ) : (
        <ul className="flex min-w-0 flex-col gap-2">
          {goldens.items.slice(0, OVERVIEW_LIMIT).map((golden) => (
            <li
              key={golden.version}
              className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm"
              data-testid="platform-fleet.golden"
              data-version={golden.version}
              data-state={golden.state}
            >
              <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{golden.version}</span>
              <StateLabel
                label={t(`platform-fleet.golden.state.${golden.state}`)}
                tone={GOLDEN_TONE[golden.state]}
                code={golden.state}
                testId="platform-fleet.golden.state"
              />
              <span data-testid="platform-fleet.golden.size">
                {t('platform-fleet.golden.size', { size: orNone(golden.allocated_bytes, units.bytes) })}
              </span>
              {golden.built_at !== null && (
                <span>
                  {t('platform-fleet.golden.built')}{' '}
                  <TimeLabel at={Date.parse(golden.built_at)} testId="platform-fleet.golden.built" />
                </span>
              )}
              <span data-testid="platform-fleet.golden.kept">
                {golden.kept_by_total === 1
                  ? t('platform-fleet.golden.kept.one')
                  : t('platform-fleet.golden.kept.many', { count: units.number(golden.kept_by_total) })}
              </span>
              {golden.set_aside_total > 0 && (
                <span data-testid="platform-fleet.golden.set-aside">
                  {t('platform-fleet.golden.set-aside', { count: units.number(golden.set_aside_total) })}
                </span>
              )}
              {golden.kept_by.slice(0, KEPT_SHOWN).map((vm) => (
                <NameWithId key={vm} name={t('platform-fleet.golden.vm')} id={vm} testId="platform-fleet.golden.vm" />
              ))}
            </li>
          ))}
        </ul>
      )}
      <p className="text-xs text-gray-600">
        {t('platform-fleet.goldens.reported')}{' '}
        <TimeLabel at={Date.parse(goldens.reported_at)} testId="platform-fleet.device.goldens.reported" />
      </p>
    </section>
  );
}

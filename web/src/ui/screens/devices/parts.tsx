// Small parts of the device and platform-invitation screens: the expiry select (1 h – 30 d) and a device's display
// name. Their copy button with its "Copied" state is the shared `ui/calm/CopyButton`.
import { useId } from 'react';
import { EXPIRY_HOURS } from '../../../core/org/invites';
import { useI18n } from '../../i18n';
import { expiryLabel } from '../members/InviteSection';
import { FORM_FIELD, FORM_LABEL } from '../../calm/Card';
import '../../../core/i18n/lazy/names';

/** A device's label, else the hardware name its runner proposed (`name-hint.ts`), else "Device without a name"
 *  (ADR-073). A platform device whose label is missing or exactly its hardware name (an earlier proposal) reads by
 *  the host name the hub knows for it (`host_name`, ADR-3033), as on the fleet page. */
export function deviceName(
  t: (key: string, params?: Record<string, string>) => string,
  row: {
    readonly id: string;
    readonly label: string | null;
    readonly hint?: string | null;
    readonly hub?: { readonly name_hint?: string; readonly host_name?: string } | null;
  },
) {
  const host = row.hub?.host_name;
  const hardware = row.hub?.name_hint?.trim().toLocaleLowerCase();
  if (host !== undefined && (row.label === null || row.label.trim().toLocaleLowerCase() === hardware)) return host;
  return row.label ?? row.hint ?? row.hub?.name_hint ?? t('names.device.unknown');
}

/** The expiry choice of an invitation. */
export function ExpirySelect(props: {
  readonly label: string;
  readonly value: number;
  readonly onChange: (hours: number) => void;
  readonly testId: string;
  readonly disabled?: boolean;
}) {
  const { t } = useI18n();
  const id = useId();
  return (
    // the design's field: its label above, the select the form's full width (at most 560 px)
    <label htmlFor={id} className={`${FORM_LABEL} w-full max-w-[560px]`}>
      <span>{props.label}</span>
      <select
        id={id}
        className={FORM_FIELD}
        value={props.value}
        disabled={props.disabled === true}
        onChange={(event) => props.onChange(Number(event.target.value))}
        data-testid={props.testId}
      >
        {EXPIRY_HOURS.map((value) => {
          const label = expiryLabel(value);
          return (
            <option key={value} value={value}>
              {t(label.key, { count: label.count })}
            </option>
          );
        })}
      </select>
    </label>
  );
}

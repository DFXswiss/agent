// The choice of a VM size (ADR-1085, owner rules of 2026-12-14): exactly the sizes on offer (`VM_CPUS` of
// `core/vmsize.ts`, kept equal to `sizes` of `contracts/vm/packages.json`), each named by its cores and packages; no
// free number, so no other size can be chosen. Used for a workgroup's `session_vm_cpus` (creation and settings).
import { useId } from 'react';
import { VM_CPUS } from '../../core/vmsize';
import { Info, InfoRow } from '../calm/Info';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/workvm';

export function VmCpusSelect({
  value,
  onChange,
  label,
  testId,
  disabled = false,
  note,
}: {
  readonly value: number;
  readonly onChange: (cpus: number) => void;
  readonly label: string;
  readonly testId: string;
  readonly disabled?: boolean;
  /** What the size applies to, behind the (i) of the label after the package. */
  readonly note?: string;
}) {
  const { t } = useI18n();
  const id = useId();
  return (
    <>
      <InfoRow
        info={
          <Info topic={label} testId={`${testId}.info`}>
            {t('workvm.package')}
            {note}
          </Info>
        }
      >
        <label htmlFor={id} className="font-medium">
          {label}
        </label>
      </InfoRow>
      <select
        id={id}
        className="min-h-11 rounded border border-gray-300 px-2"
        value={String(value)}
        disabled={disabled}
        onChange={(event) => onChange(Number(event.target.value))}
        data-testid={testId}
      >
        {VM_CPUS.map((cpus) => (
          <option key={cpus} value={String(cpus)}>
            {t('workvm.size.option', { cpus })}
          </option>
        ))}
      </select>
    </>
  );
}

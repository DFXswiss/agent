// The agent of a new task (ADR-1027; built like `ModelChoice.tsx` and `IdentityChoice.tsx`; the composer agent field of
// #431 by joshuakrueger-dfx, carried over and rebuilt on the hub's table): one select "Agent" in the composer, shown
// only while the hub has `multi_agent` on. It offers the combinations the hub lists for the workgroup
// (`agent_combinations` of `GET /v1/workgroups/{wg}`, `core/tasks/combination.ts`) in the hub's order, each named
// "<program> – <family>, <kind>", and starts on the workgroup's default (`agent_default`), which is marked as such.
// The client computes no availability: whether a device can run the program, a credential exists or the relay is
// there, the hub answers when the task is sent (its refusal is the composer's error, with the missing part). The one
// exception is the owner's open decision on the subscription logins of the relayed families (`awaitingOwner`): those
// rows stay listed, disabled and marked "awaiting owner decision", with a note below the select, and the field never
// starts on one (the hub refuses them).
//
// `useAgentSetup` reads the default and the list for a workgroup, anew whenever the workgroup or the switch changes (no
// cache: the page shows what the hub holds now). `useCombinationText` names programs, families and kinds in the
// reader's language; a value the catalog does not know is shown as the hub sent it.
import { useEffect, useId, useState } from 'react';
import {
  type AgentSetup,
  type AgentTriple,
  type Combination,
  awaitingOwner,
  combinationKey,
  loadAgentSetup,
  sameTriple,
} from '../../core/tasks/combination';
import { requestErrorCode } from '../../core/requests/client';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/combination';

export type AgentSetupRead =
  | { readonly status: 'off' }
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly setup: AgentSetup }
  | { readonly status: 'error'; readonly code: string };

/** The agent setup of `wg` while `on` (the hub's `multi_agent`); `off` without a request otherwise. */
export function useAgentSetup(wg: string, on: boolean): AgentSetupRead {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly wg: string; readonly value: AgentSetupRead } | null>(null);
  useEffect(() => {
    if (!on) return;
    let live = true;
    loadAgentSetup(app.tasks, wg).then(
      (setup) => live && setRead({ wg, value: { status: 'ready', setup } }),
      (error: unknown) => live && setRead({ wg, value: { status: 'error', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, wg, on]);
  if (!on) return { status: 'off' };
  return read?.wg === wg ? read.value : { status: 'loading' };
}

/** The words of the parts of a combination. */
export function useCombinationText(): {
  readonly program: (code: string) => string;
  readonly family: (code: string) => string;
  readonly kind: (code: string) => string;
  readonly triple: (triple: AgentTriple) => string;
} {
  const { t } = useI18n();
  // a code the catalog does not know is shown as the hub sent it (translate answers the key itself)
  const name = (area: string, code: string) => {
    const key = `combination.${area}.${code}`;
    const text = t(key);
    return text === key ? code : text;
  };
  const program = (code: string) => name('program', code);
  const family = (code: string) => name('family', code);
  const kind = (code: string) => name('kind', code);
  const triple = (value: AgentTriple) =>
    t('combination.option', {
      program: program(value.agent_program),
      family: family(value.provider_family),
      kind: kind(value.access_kind),
    });
  return { program, family, kind, triple };
}

/** The triple an agent field starts on: the workgroup's default when the hub lists it, else the first listed one - in
 *  both cases only a row that does not await the owner's decision. */
export function initialTriple(setup: AgentSetup): AgentTriple | null {
  const offered = setup.combinations.filter((row) => !awaitingOwner(row));
  const listed = offered.find((row) => sameTriple(row, setup.default));
  return listed ?? offered[0] ?? null;
}

export function AgentChoice({
  setup,
  value,
  onChange,
  disabled = false,
  testId,
  label,
}: {
  readonly setup: AgentSetup;
  /** The chosen triple (one of `setup.combinations`). */
  readonly value: AgentTriple;
  readonly onChange: (value: AgentTriple) => void;
  readonly disabled?: boolean;
  readonly testId: string;
  /** The label (default: "Agent" of the composer). */
  readonly label?: string;
}) {
  const { t } = useI18n();
  const id = useId();
  const text = useCombinationText();
  const fallback: Combination | null = setup.default;
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm">
        {label ?? t('combination.composer.label')}
      </label>
      <select
        id={id}
        className="min-h-11 rounded border border-gray-400 px-3"
        value={combinationKey(value)}
        disabled={disabled}
        onChange={(event) => {
          const found = setup.combinations.find((row) => combinationKey(row) === event.target.value);
          if (found !== undefined && !awaitingOwner(found)) onChange(found);
        }}
        data-testid={testId}
      >
        {setup.combinations.map((row) => {
          const name = sameTriple(row, fallback)
            ? t('combination.option.default', { combination: text.triple(row) })
            : text.triple(row);
          return (
            <option
              key={combinationKey(row)}
              value={combinationKey(row)}
              disabled={awaitingOwner(row)}
              data-default={String(sameTriple(row, fallback))}
              data-awaiting={String(awaitingOwner(row))}
              data-testid={`${testId}.option`}
            >
              {awaitingOwner(row) ? t('combination.option.awaiting', { combination: name }) : name}
            </option>
          );
        })}
      </select>
      {setup.combinations.some(awaitingOwner) && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.awaiting`}>
          {t('combination.awaiting.note')}
        </p>
      )}
    </div>
  );
}

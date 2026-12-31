// The agent of a new task (ADR-1027; built like `ModelChoice.tsx` and `IdentityChoice.tsx`; the composer agent field of
// #431 by joshuakrueger-dfx, carried over and rebuilt on the hub's table): one select "Agent" in the composer, shown
// only while the hub has `multi_agent` on. It offers the combinations the hub lists for the workgroup
// (`agent_combinations` of `GET /v1/workgroups/{wg}`, `core/tasks/combination.ts`) in the hub's order, each named
// "<program> – <family>, <kind>", and starts on the workgroup's default (`agent_default`), which is marked as such.
// The client computes no availability: whether a device can run the program, a credential exists or the relay is
// there, the hub answers when the task is sent (its refusal is the composer's error, with the missing part). A row the
// hub holds back (`held` of the row, e.g. `owner_decision_open` for the subscription logins awaiting the owner's
// decision) stays listed, disabled and marked with the hub's reason, with a note below the select, and the field never
// starts on one. The migrated default of a workgroup (the creator's current access) is the composer's first option
// "your current access": left on it, the task names no combination and the hub chooses it.
//
// `useAgentSetup` reads the default and the list for a workgroup, anew whenever the workgroup or the switch changes (no
// cache: the page shows what the hub holds now). `useCombinationText` names programs, families and kinds in the
// reader's language; a value the catalog does not know is shown as the hub sent it.
import { useEffect, useId, useState } from 'react';
import {
  type AgentSetup,
  type AgentTriple,
  type Combination,
  combinationKey,
  loadAgentSetup,
  offered,
  sameTriple,
} from '../../core/tasks/combination';
import { requestErrorCode } from '../../core/requests/client';
import { useI18n } from '../i18n';
import { type PickerOption, PickerSelect } from '../lists/PickerSelect';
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
  /** `null`: a task whose program no hub named (`programOf`) - the neutral words, never those of one program. */
  readonly program: (code: string | null) => string;
  readonly agent: (code: string | null) => string;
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
  const program = (code: string | null) => (code === null ? t('combination.program.unnamed') : name('program', code));
  // how a line calls the agent of a program: its short name, else the program's name
  const agent = (code: string | null) => {
    if (code === null) return t('combination.agent.unnamed');
    const short = name('agent', code);
    return short === code ? program(code) : short;
  };
  const family = (code: string) => name('family', code);
  const kind = (code: string) => name('kind', code);
  const triple = (value: AgentTriple) =>
    t('combination.option', {
      program: program(value.agent_program),
      family: family(value.provider_family),
      kind: kind(value.access_kind),
    });
  return { program, agent, family, kind, triple };
}

/** The words of a `held` code of the hub (an unknown one: "not offered now"). */
export function useHeldText(): (held: string) => string {
  const { t } = useI18n();
  return (held) => {
    const key = `combination.held.${held}`;
    const text = t(key);
    return text === key ? t('combination.held.other') : text;
  };
}

/** The first row an agent field may start on: the workgroup's default when the hub lists it and lets it be chosen,
 *  else the first row it lets be chosen; null when there is none. */
export function initialTriple(setup: AgentSetup): AgentTriple | null {
  const choosable = setup.combinations.filter(offered);
  return choosable.find((row) => sameTriple(row, setup.default)) ?? choosable[0] ?? null;
}

/** The value of the option "your current access" (the migrated default): no combination is sent. */
const CURRENT = '';

export function AgentChoice({
  setup,
  value,
  onChange,
  current = false,
  disabled = false,
  testId,
  label,
}: {
  readonly setup: AgentSetup;
  /** The chosen row (one of `setup.combinations`), or null for "your current access" (with `current`). */
  readonly value: AgentTriple | null;
  readonly onChange: (value: AgentTriple | null) => void;
  /** Offer the migrated default "your current access" first (the composer; never the default editor). */
  readonly current?: boolean;
  readonly disabled?: boolean;
  readonly testId: string;
  /** The label (default: "Agent" of the composer). */
  readonly label?: string;
}) {
  const { t } = useI18n();
  const id = useId();
  const text = useCombinationText();
  const heldText = useHeldText();
  const fallback: Combination | null = setup.default;
  const held = [...new Set(setup.combinations.filter((row) => !offered(row)).map((row) => row.held!))];
  const options: readonly PickerOption[] = [
    ...(current
      ? [
          {
            value: CURRENT,
            label: t('combination.option.current'),
            attributes: { 'data-default': 'true', 'data-testid': `${testId}.option` },
          },
        ]
      : []),
    ...setup.combinations.map((row) => {
      const name = sameTriple(row, fallback)
        ? t('combination.option.default', { combination: text.triple(row) })
        : text.triple(row);
      return {
        value: combinationKey(row),
        label: offered(row) ? name : t('combination.option.held', { combination: name, reason: heldText(row.held!) }),
        disabled: !offered(row),
        attributes: {
          'data-default': String(sameTriple(row, fallback)),
          'data-held': row.held ?? '',
          'data-testid': `${testId}.option`,
        },
      };
    }),
  ];
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm">
        {label ?? t('combination.composer.label')}
      </label>
      <PickerSelect
        id={id}
        className="min-h-11 rounded border border-gray-400 px-4"
        options={options}
        value={value === null ? CURRENT : combinationKey(value)}
        disabled={disabled}
        onChange={(key) => {
          if (current && key === CURRENT) return onChange(null);
          const found = setup.combinations.find((row) => combinationKey(row) === key);
          if (found !== undefined && offered(found)) onChange(found);
        }}
        testId={testId}
      />
      {held.map((code) => (
        <p key={code} className="text-xs text-gray-600" data-testid={`${testId}.held`} data-held={code}>
          {t(
            code === 'owner_decision_open'
              ? 'combination.held.note.owner_decision_open'
              : 'combination.held.note.other',
          )}
        </p>
      ))}
    </div>
  );
}

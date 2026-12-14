// The type icon of a task and the priority icon of an urgency (ADR-906 section 10; work package WM-06). Each is an image
// with an accessible name ("Type: Bug", "Priority: High") that stands in place of the word; the drawings are those of
// `icons.tsx`, in the theme's tokens. A built-in type has its own colour; an own type the colour of its colour name
// (the label colours of ADR-455), or the colour of a task while it names none.
import type { ColorName, IconCode, UrgencyCode } from '../../core/work/codes';
import type { TypeLabel } from '../../core/work/naming';
import { useI18n } from '../i18n';
import { BAR_PATHS, PathIcon, PRIORITY_BARS, TYPE_PATHS } from './icons';
import '../../core/i18n/lazy/tickets';
import '../../core/i18n/lazy/work';

/** The stroke colour of each built-in type's icon. */
export const BUILT_IN_COLOR: Readonly<Record<string, string>> = {
  epic: 'text-theme-work-type-epic',
  story: 'text-theme-work-type-story',
  task: 'text-theme-work-type-task',
  bug: 'text-theme-work-type-bug',
  subtask: 'text-theme-work-type-subtask',
};

/** The text colour of each colour name: the stroke of an own type's icon. */
export const COLOR_TEXT: Readonly<Record<ColorName, string>> = {
  gray: 'text-theme-work-gray-text',
  red: 'text-theme-work-red-text',
  orange: 'text-theme-work-orange-text',
  yellow: 'text-theme-work-yellow-text',
  green: 'text-theme-work-green-text',
  blue: 'text-theme-work-blue-text',
  purple: 'text-theme-work-purple-text',
  pink: 'text-theme-work-pink-text',
};

/** The surface of each colour name (avatars, epic badges). */
export const COLOR_SURFACE: Readonly<Record<ColorName, string>> = {
  gray: 'bg-theme-work-gray-surface',
  red: 'bg-theme-work-red-surface',
  orange: 'bg-theme-work-orange-surface',
  yellow: 'bg-theme-work-yellow-surface',
  green: 'bg-theme-work-green-surface',
  blue: 'bg-theme-work-blue-surface',
  purple: 'bg-theme-work-purple-surface',
  pink: 'bg-theme-work-pink-surface',
};

/** The stroke colour of a type label. */
export function typeColor(type: TypeLabel): string {
  if (type.name === null && type.color === null) return BUILT_IN_COLOR[type.builtIn]!;
  return type.color !== null && type.color in COLOR_TEXT ? COLOR_TEXT[type.color as ColorName] : BUILT_IN_COLOR.task!;
}

/** The type icon (`size`: Tailwind size classes, default 16 px). */
export function TypeIcon({
  type,
  size = 'h-4 w-4',
  testId = 'work.type',
}: {
  readonly type: TypeLabel;
  readonly size?: string;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const name = type.name ?? t(`work.type.${type.builtIn}`);
  return (
    <span
      role="img"
      aria-label={t('work.type.label', { name })}
      className={`inline-flex shrink-0 ${typeColor(type)}`}
      data-testid={testId}
      data-icon={type.icon}
      data-type={type.builtIn}
    >
      <PathIcon paths={TYPE_PATHS[type.icon]} className={size} />
    </span>
  );
}

/** One icon code alone (a picker of icons, a legend): its drawing with the name of its code. */
export function IconOfCode({ code, className = 'h-4 w-4' }: { readonly code: IconCode; readonly className?: string }) {
  return <PathIcon paths={TYPE_PATHS[code]} className={className} testId={`work.icon.${code}`} />;
}

/** The priority icon of an urgency: a signal of one to four lit bars, the fourth level in the colour of danger. */
export function PriorityIcon({
  urgency,
  size = 'h-4 w-4',
  testId = 'work.priority',
}: {
  readonly urgency: UrgencyCode;
  readonly size?: string;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const lit = PRIORITY_BARS[urgency];
  const on = urgency === 'urgent' ? 'text-theme-work-priority-urgent' : 'text-theme-work-priority';
  return (
    <span
      role="img"
      aria-label={t('work.priority.label', { urgency: t(`tickets.urgency.${urgency}`) })}
      className="inline-flex shrink-0"
      data-testid={testId}
      data-urgency={urgency}
    >
      <svg
        aria-hidden="true"
        className={`${size} shrink-0 fill-none stroke-current stroke-[3]`}
        strokeLinecap="round"
        viewBox="0 0 24 24"
      >
        {BAR_PATHS.map((d, index) => (
          <path
            key={d}
            d={d}
            className={`stroke-current ${index < lit ? on : 'text-theme-work-priority-off'}`}
            data-lit={index < lit}
          />
        ))}
      </svg>
    </span>
  );
}

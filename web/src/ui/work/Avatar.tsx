// The avatar of a person (ADR-906 section 10, "Lozenges, icons, avatars"; work package WM-06): the person's initials on
// one of the eight label colours (ADR-455), chosen by the user ID, so a person has the same colour everywhere and on
// every device. There is no picture. The name beside it says who it is; where no name stands beside it the avatar is an
// image named by the person's name.
import { COLORS, type ColorName } from '../../core/work/codes';
import { useI18n } from '../i18n';
import { COLOR_SURFACE } from './TypeIcon';
import '../../core/i18n/lazy/work';

const TEXT: Readonly<Record<ColorName, string>> = {
  gray: 'text-theme-work-gray-text',
  red: 'text-theme-work-red-text',
  orange: 'text-theme-work-orange-text',
  yellow: 'text-theme-work-yellow-text',
  green: 'text-theme-work-green-text',
  blue: 'text-theme-work-blue-text',
  purple: 'text-theme-work-purple-text',
  pink: 'text-theme-work-pink-text',
};

/** The colour of a user ID: the same for the same ID, spread over the eight colours. */
export function avatarColor(userId: string): ColorName {
  let hash = 0;
  for (const char of userId) hash = (hash * 31 + char.codePointAt(0)!) % 1_000_003;
  return COLORS[hash % COLORS.length]!;
}

/** Up to two initials of a name: the first letters of its first and last word, upper case; "?" for none. */
export function initials(name: string | null): string {
  const words = (name ?? '')
    .trim()
    .split(/\s+/u)
    .filter((word) => /\p{L}|\p{N}/u.test(word));
  if (words.length === 0) return '?';
  const first = (word: string) => [...word].find((char) => /\p{L}|\p{N}/u.test(char))!;
  const letters = words.length === 1 ? [first(words[0]!)] : [first(words[0]!), first(words.at(-1)!)];
  return letters.join('').toLocaleUpperCase();
}

export function Avatar({
  userId,
  name,
  labelled = false,
  size = 'h-6 w-6 text-[0.625rem]',
  testId = 'work.avatar',
}: {
  readonly userId: string;
  /** The person's shown name, null when it is not known. */
  readonly name: string | null;
  /** No name stands beside the avatar: it is an image named by the person's name. */
  readonly labelled?: boolean;
  readonly size?: string;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const color = avatarColor(userId);
  return (
    <span
      className={`inline-flex shrink-0 select-none items-center justify-center rounded-full font-semibold ${size} ${COLOR_SURFACE[color]} ${TEXT[color]}`}
      data-testid={testId}
      data-color={color}
      {...(labelled
        ? { role: 'img', 'aria-label': name ?? t('work.avatar.unknown') }
        : { 'aria-hidden': true as const })}
    >
      {initials(name)}
    </span>
  );
}

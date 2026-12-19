// Settings sections discovered at `src/ui/settings/sections/<area>/index.tsx` (export `section`, ADR-027 §4). Each
// names the page it is shown on (`settings/pages.ts`, ADR-642).
import type { ComponentType } from 'react';
import { collect, hasShape, ordered, type ModuleMap, type Ordered } from '../../core/registry';
import type { FeatureCheck } from '../../core/work/features';
import { isSettingsPage, type SettingsPage } from '../settings/pages';

export interface SettingsSection extends Ordered {
  readonly titleKey: string;
  readonly page: SettingsPage;
  readonly Component: ComponentType;
  /** The feature of the hub the section belongs to (`core/work/features.ts`, ADR-906 section 11): its page shows it
   *  only while the hub has that feature switched on. Absent: always shown. */
  readonly feature?: string;
  /** The count beside the title in the head of the section's card (the DFX Work design: "Passkeys 2"); renders
   *  nothing while there is none. */
  readonly Count?: ComponentType;
  /** The quiet tools at the right of the head of the section's card ("Add a passkey"). */
  readonly Tools?: ComponentType;
  /** Sections of one page with the same card share one card with this heading (the catalog key): the design's card
   *  "Interface" holds the theme and the language; each section then brings its own field label. */
  readonly card?: string;
  /** The section draws the head of its card itself (`SectionHead`): its tools act on the section's own state (the
   *  personal rules' "Save rules", push's "On this device"). */
  readonly ownHead?: boolean;
}

const sectionModules: ModuleMap = import.meta.glob('../settings/sections/*/index.tsx', { eager: true });

const isSection = (value: unknown): value is SettingsSection =>
  hasShape(value, { id: 'string', order: 'number', titleKey: 'string', Component: 'component' }) &&
  isSettingsPage((value as { readonly page?: unknown }).page) &&
  ['string', 'undefined'].includes(typeof (value as { readonly feature?: unknown }).feature);

/** The sections of `page` a hub with the features of `on` shows, in their order. */
export function shownSections(
  sections: readonly SettingsSection[],
  page: SettingsPage,
  on: FeatureCheck,
): SettingsSection[] {
  return sections.filter((section) => section.page === page && (section.feature === undefined || on(section.feature)));
}

export function settingsSections(modules: ModuleMap = sectionModules): SettingsSection[] {
  return ordered(collect(modules, 'section', isSection).map((entry) => entry.value));
}

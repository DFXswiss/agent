// Settings sections discovered at `src/ui/settings/sections/<area>/index.tsx` (export `section`, ADR-027 §4). Each
// names the page it is shown on (`settings/pages.ts`, ADR-642).
import type { ComponentType } from 'react';
import { collect, hasShape, ordered, type ModuleMap, type Ordered } from '../../core/registry';
import { isSettingsPage, type SettingsPage } from '../settings/pages';

export interface SettingsSection extends Ordered {
  readonly titleKey: string;
  readonly page: SettingsPage;
  readonly Component: ComponentType;
}

const sectionModules: ModuleMap = import.meta.glob('../settings/sections/*/index.tsx', { eager: true });

const isSection = (value: unknown): value is SettingsSection =>
  hasShape(value, { id: 'string', order: 'number', titleKey: 'string', Component: 'component' }) &&
  isSettingsPage((value as { readonly page?: unknown }).page);

export function settingsSections(modules: ModuleMap = sectionModules): SettingsSection[] {
  return ordered(collect(modules, 'section', isSection).map((entry) => entry.value));
}

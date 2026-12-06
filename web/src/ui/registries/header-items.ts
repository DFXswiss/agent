// Header items discovered at `src/ui/shell/header/<area>.tsx` (export `headerItem`, ADR-027 §4), e.g. the org
// switcher and the notification bell.
import type { ComponentType } from 'react';
import { collect, hasShape, ordered, type ModuleMap, type Ordered } from '../../core/registry';

export interface HeaderItem extends Ordered {
  /** The shell placement: the bell is in the white band from 861 px and the header row from 768 to 860 px. */
  readonly slot: 'brand' | 'footer';
  readonly Component: ComponentType;
}

const headerModules: ModuleMap = import.meta.glob('../shell/header/*.tsx', { eager: true });

const isHeaderItem = (value: unknown): value is HeaderItem => {
  if (!hasShape(value, { id: 'string', order: 'number', slot: 'string', Component: 'component' })) return false;
  const item = value as { readonly slot: string };
  return item.slot === 'brand' || item.slot === 'footer';
};

export function headerItems(modules: ModuleMap = headerModules): HeaderItem[] {
  return ordered(collect(modules, 'headerItem', isHeaderItem).map((entry) => entry.value));
}

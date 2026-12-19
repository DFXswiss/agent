// Whether the page is shown (`core/net/visibility.ts`): a screen defers its reads while its tab is hidden and reads
// at once when it is shown again.
import { useSyncExternalStore } from 'react';
import { pageHidden, subscribeVisibility } from '../../core/net/visibility';

const shown = (): boolean => !pageHidden();

export function usePageShown(): boolean {
  return useSyncExternalStore(subscribeVisibility, shown, () => true);
}

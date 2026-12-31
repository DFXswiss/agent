// The state a session is shown with, from the waits of its task in the store (`core/sessions/shown.ts`, ADR-4759).
import { selectShownState } from '../../core/sessions/shown';
import { useAppEnv } from '../shell/context';
import { useStore } from './useStore';

export function useShownState(session: string, state: string, task?: string): string {
  const { app } = useAppEnv();
  return useStore((store) => selectShownState(store.tasks, session, state, task), app.store);
}

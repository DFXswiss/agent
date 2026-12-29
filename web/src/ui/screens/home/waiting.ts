// What Home's tile "Waiting for you" counts (the prototype's `forMe`), shared with the red count of the entry Home
// (`Badge.tsx`): the reader's tasks in the overview `waiting` (the states "Waiting" and "Waiting for merge").
import { filterKey, MINE } from '../../../core/tasks/filters';

export const WAITING_KEY = filterKey({ mine: MINE, overview: 'waiting' });

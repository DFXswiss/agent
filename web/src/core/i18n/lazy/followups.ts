// The texts of the area `followups` (a write that follows an action and failed, `ui/followups/FailedStep.tsx`): used only
// by lazily loaded parts, so they are added to the catalogs when the first of them loads, not with the first load
// (06-web.md section 12.2). Import this module for its effect from every part that shows a `followups.*` text.
import { extendCatalogs } from '..';
import de from './followups.de.json';
import en from './followups.en.json';

extendCatalogs('followups', { de, en });

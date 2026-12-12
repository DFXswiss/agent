// The texts of the area `combination` (ADR-1027: the agent of a task - program, provider family, access kind - in the
// composer, on the task page and in the workgroup settings, and the sentences of the failure `combination_unavailable`
// per `detail`): used only by lazily loaded parts, so they are added to the catalogs when the first of them loads
// (06-web.md section 12.2). Import this module for its effect from every part that shows a `combination.*` text.
import { extendCatalogs } from '..';
import de from './combination.de.json';
import en from './combination.en.json';

extendCatalogs('combination', { de, en });

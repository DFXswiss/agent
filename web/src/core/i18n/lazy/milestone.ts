// The texts of the area `milestone` (the pages of milestones, their line on Home and their links on a task's tab
// "Details", ADR-1049 section 9): used only by lazily loaded parts, so they are added to the catalogs when the first of
// them loads, not with the first load (06-web.md section 12.2). The navigation entry and the sentences of the
// notifications are first-load texts of the area `milestones`.
import { extendCatalogs } from '..';
import de from './milestone.de.json';
import en from './milestone.en.json';

extendCatalogs('milestone', { de, en });

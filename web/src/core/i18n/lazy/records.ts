// The texts of the area `records` (the records of a pull request on its page and the to-do list of a task,
// docs/platform/pull-request-records.md): used only by lazily loaded parts behind the switches `pull_records` and
// `task_todos`, so they are added to the catalogs when the first of them loads, not with the first load (06-web.md
// section 12.2).
import { extendCatalogs } from '..';
import de from './records.de.json';
import en from './records.en.json';

extendCatalogs('records', { de, en });

// The texts of the area `query` (ADR-906 section 6, work package WM-11: the query field, its completion and the saved
// filters of the task overview): used only by lazily loaded screens, so they are added to the catalogs when the first
// of them loads (06-web.md section 12.2). Import this module for its effect from every part that shows a `query.*`
// text.
import { extendCatalogs } from '..';
import de from './query.de.json';
import en from './query.en.json';

extendCatalogs('query', { de, en });

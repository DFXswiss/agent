// The texts of the area `calm` (the shared building blocks of calm pages, ADR-796: overview, sub-page, filters, time,
// copy of an ID, table and actions): used only by lazily loaded screens, so they are added to the catalogs when the
// first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every
// part that shows a `calm.*` text.
import { extendCatalogs } from '..';
import de from './calm.de.json';
import en from './calm.en.json';

extendCatalogs('calm', { de, en });

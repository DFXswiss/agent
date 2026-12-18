// The texts of the area `merge` (the section "Merge through the hub" of a pull request's page and the sections of merge
// grants and the merge freeze of a workgroup's settings, ADR-1660): used only by lazily loaded parts, so they are added
// to the catalogs when the first of them loads, not with the first load (06-web.md section 12.2).
import { extendCatalogs } from '..';
import de from './merge.de.json';
import en from './merge.en.json';

extendCatalogs('merge', { de, en });

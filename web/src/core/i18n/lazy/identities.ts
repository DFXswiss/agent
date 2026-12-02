// The texts of the area `identities` (the GitHub accounts: own and company accounts, the default of a workgroup, the
// account of a task and of an operation, ADR-078): used only by lazily loaded parts, so they are added to the catalogs
// when the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect
// from every part that shows an `identities.*` text; the navigation label of the first load is the area `githubnav`.
import { extendCatalogs } from '..';
import de from './identities.de.json';
import en from './identities.en.json';

extendCatalogs('identities', { de, en });

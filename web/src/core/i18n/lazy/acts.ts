// The texts of the area `acts` (what a person does on GitHub through their own account, ADR-3726): added to the catalogs
// when the page of a pull request loads, not with the first load (06-web.md section 12.2). Import this module for its
// effect from every part that shows an `acts.*` text.
import { extendCatalogs } from '..';
import de from './acts.de.json';
import en from './acts.en.json';

extendCatalogs('acts', { de, en });

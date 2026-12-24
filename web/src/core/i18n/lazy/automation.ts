// The texts of the area `automation` (the automation rules of an organization and of a topic, ADR-906 section 8; work
// package WM-15a): used only by the lazily loaded automation pages, so they are added to the catalogs when the first of
// them loads (06-web.md section 12.2). Import this module for its effect from every part that shows an `automation.*`
// text.
import { extendCatalogs } from '..';
import de from './automation.de.json';
import en from './automation.en.json';

extendCatalogs('automation', { de, en });

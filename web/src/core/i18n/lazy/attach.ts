// The texts of the area `attach` (files and images attached to a prompt, ADR-102): used only by lazily loaded parts
// (the composer's attachment row and the attachments of a prompt in the chat), so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows an `attach.*` text.
import { extendCatalogs } from '..';
import de from './attach.de.json';
import en from './attach.en.json';

extendCatalogs('attach', { de, en });

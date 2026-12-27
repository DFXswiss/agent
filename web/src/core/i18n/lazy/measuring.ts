// The texts of the area `measuring` (the measuring runs of develop, ADR-2852): used only by their lazily loaded screen
// and by the link to it on the repository overview, so they are added to the catalogs when one of them loads
// (06-web.md section 12.2).
import { extendCatalogs } from '..';
import de from './measuring.de.json';
import en from './measuring.en.json';

extendCatalogs('measuring', { de, en });

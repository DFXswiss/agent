// The texts of the area `direct` (direct messages, ADR-1050): used only by the lazily loaded screens of the messages,
// so they are added to the catalogs when the first of them loads (06-web.md section 12.2). The navigation label and the
// control on the member list are in the start catalog `messages`.
import { extendCatalogs } from '..';
import de from './direct.de.json';
import en from './direct.en.json';

extendCatalogs('direct', { de, en });

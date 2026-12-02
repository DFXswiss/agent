// The texts of the area `prf-places` (where a passkey that can open the user's data is created, and the warning before
// a passkey is created in a browser without PRF support, 06-web.md section 3.3): used only by `PrfPlaces` and
// `PrfWarning` on lazily loaded screens, so they are added to the catalogs when the first of them loads, not with the
// first load (06-web.md section 12.2). Import this module for its effect from every part that shows a `prf-places.*`
// text.
import { extendCatalogs } from '..';
import de from './prf-places.de.json';
import en from './prf-places.en.json';

extendCatalogs('prf-places', { de, en });

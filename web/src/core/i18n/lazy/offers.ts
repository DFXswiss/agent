// The texts of the area `offers` (the public page of the offers and prices at `/offers`, KONZEPT E-84 point 8): used
// only by its lazily loaded screen, so they are added to the catalogs when it loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows an `offers.*` text.
import { extendCatalogs } from '..';
import de from './offers.de.json';
import en from './offers.en.json';

extendCatalogs('offers', { de, en });

// The texts of the area `connect` (connecting an agent or a main orchestrator, `/connect`, and the agent notice of an
// invitation): used only by lazily loaded screens, so they are added to the catalogs when the first of them loads, not
// with the first load (06-web.md section 12.2). Import this module for its effect from every part that shows a
// `connect.*` text.
import { extendCatalogs } from '..';
import de from './connect.de.json';
import en from './connect.en.json';

extendCatalogs('connect', { de, en });

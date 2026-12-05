// The texts of the area `agents` (the settings section of the connected agents and their security activity): used
// only by the lazily loaded settings, so they are added to the catalogs when it loads, not with the first load
// (06-web.md section 12.2). Import this module for its effect from every part that shows an `agents.*` text.
import { extendCatalogs } from '..';
import de from './agents.de.json';
import en from './agents.en.json';

extendCatalogs('agents', { de, en });

// The texts of the area `work` (the shared parts of work management, `ui/work/`; ADR-906 section 10, WM-06): shown
// only while the hub has work management on, so they are added to the catalogs when the first part that shows one
// loads (06-web.md section 12.2). Import this module for its effect from every part that shows a `work.*` text.
import { extendCatalogs } from '..';
import de from './work.de.json';
import en from './work.en.json';

extendCatalogs('work', { de, en });

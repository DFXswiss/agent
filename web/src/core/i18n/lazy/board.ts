// The texts of the area `board` (the status board of a topic, the full list of one of its columns and the list of its
// lanes; ADR-906 sections 3 and 10, WM-20): shown only while the hub has work management on, so they are added to the
// catalogs when the first part that shows one loads (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `board.*` text.
import { extendCatalogs } from '..';
import de from './board.de.json';
import en from './board.en.json';

extendCatalogs('board', { de, en });

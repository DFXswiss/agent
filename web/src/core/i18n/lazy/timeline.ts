// The texts of the area `timeline` (the timeline of a topic, its full list and the dates of a task on the task page and
// in "Create"; ADR-906 sections 5 and 10, WM-22): shown only while the hub has work management on, so they are added to
// the catalogs when the first part that shows one loads (06-web.md section 12.2). Import this module for its effect
// from every part that shows a `timeline.*` text.
import { extendCatalogs } from '..';
import de from './timeline.de.json';
import en from './timeline.en.json';

extendCatalogs('timeline', { de, en });

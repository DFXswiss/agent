export const MENU_ICON_IDS = [
  'home',
  'work',
  'orchestrator',
  'ai',
  'community',
  'org',
  'watch',
  'support',
  'platform',
] as const;

/** Path-only icon data keeps the initial shell chunk free of a duplicated SVG tree for every navigation item. */
const PATHS: Readonly<Record<string, string>> = {
  home: 'M3 10l9-7 9 7v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  work: 'M9 11l3 3L22 4M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11',
  tasks: 'M9 11l3 3L22 4M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11',
  orchestrator: 'M12 3v6M5 15v6m14-6v6M5 15h14M5 12V9h14v3M2 21h6m8 0h6M9 3h6',
  ai: 'M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zM2 10h20',
  community: 'M21 11.5a8.4 8.4 0 0 1-9 8.4 8.6 8.6 0 0 1-3.8-.9L3 21l1.9-5.7A8.4 8.4 0 1 1 21 11.5z',
  org: 'M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0zm10 14v-2a4 4 0 0 0-3-3.9',
  watch: 'M22 12h-4l-3 9L9 3l-3 9H2',
  support:
    'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0zm-6 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0zM5.6 5.6l4.3 4.3m4.2 4.2 4.3 4.3m0-12.8-4.3 4.3m-4.2 4.2-4.3 4.3',
  platform: 'M4 20V10m8 10V4m8 16v-7M1 20h22M2 10h4M10 4h4m4 9h4',
  notifications: 'M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9m-4.3 13a2 2 0 0 1-3.4 0',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  account: 'M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M14 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  settings:
    'M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zm0-13v3m0 13v3M2.5 12h3m13 0h3M5.3 5.3l2.1 2.1m9.2 9.2 2.1 2.1m0-13.4-2.1 2.1M7.4 16.6l-2.1 2.1',
  chevron: 'M9 6l6 6-6 6',
  // the two actions of work management in the header (WM-18): the search and "Create"
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zm10 3-5.2-5.2',
  plus: 'M12 5v14M5 12h14',
  // the account menu (the design's shell): preferences, devices, sign out
  preferences: 'M3 6h4m4 0h10M3 18h10m4 0h4M11 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0M17 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0',
  devices: 'M3 4h13v6M3 4v13h9M1 20h11M16 11h6v10h-6z',
  signout: 'M10 3H4v18h6M9 12h12m-5-5 5 5-5 5',
};

/** An icon button of the header (the design's topbar): 44 x 44, the 20 px icon in the secondary text colour, current
 *  in the accent. */
export const HEADER_ICON_BUTTON =
  'relative flex h-11 w-11 shrink-0 items-center justify-center rounded text-gray-600 hover:bg-gray-100 ' +
  'hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 ' +
  'aria-[current=page]:text-blue-800';

/** The shared stroke icon of a shell item; unknown extension items deliberately keep their text-only form. */
export function ShellIcon({ id, className = 'h-5 w-5' }: { readonly id: string; readonly className?: string }) {
  const path = PATHS[id];
  if (path === undefined) return null;
  return (
    <svg
      aria-hidden="true"
      className={`${className} shrink-0 fill-none stroke-current stroke-2`}
      strokeLinecap="round"
      strokeLinejoin="round"
      viewBox="0 0 24 24"
      data-testid={`shell.icon.${id}`}
    >
      <path d={path} />
    </svg>
  );
}

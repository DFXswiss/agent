// How many characters of an ID a page shows (`ShortId.tsx`). A module of its own, so the shell's account menu, which
// shows the short user ID, takes the length without the copy control of `ShortId` (the initial JS budget,
// `web/build/budget.ts`).

/** How many characters of an ID are shown. */
export const SHORT_ID = 8;

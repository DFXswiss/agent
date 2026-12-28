// The order of the reads and the writes of subscriptions in this page. A record says something about a write only when its
// read was started after that write had ended: one already under way may have been answered before. So the start of a read
// (`Subscription.readAt`) and the end of a write each take the next number, and the numbers are compared, never the time.
let last = 0;

/** The next number: greater than every one given before. */
export const nextInOrder = (): number => (last += 1);

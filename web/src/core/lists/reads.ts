// The numbers of the reads that start a list of the store over (`core/attention/load.ts`, `core/agents/people.ts`,
// `core/agents/ofPerson.ts`).
let reads = 0;

/** The number of a read that starts now, higher than that of every read before it. A list keeps the number of the read
 *  it started over with, so an answer can tell that the list was replaced since it was asked for: a cursor cannot, two
 *  reads may end at the same one. */
export function nextRead(): number {
  reads += 1;
  return reads;
}

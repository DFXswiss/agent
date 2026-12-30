// A time cell of a card table (`ResponsiveTable`) or of its list page (`ColumnRow`) that names its column: on a phone
// neither shows a head, and two times beside each other say nothing without their names; from `md` the column's head, or
// the row of the list page, names it.
import type { ReactNode } from 'react';

export function TimeCell({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <span className="inline-flex flex-wrap items-baseline gap-1">
      <span className="font-sans md:hidden">{label}</span>
      {children}
    </span>
  );
}

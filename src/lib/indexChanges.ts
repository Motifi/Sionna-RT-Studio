/** Align ordered changes across replays. Never pick one of several occurrences. */
export function indexChanges<T extends { from: string; to: string }>(
  groups: readonly (readonly T[])[],
): { from: string; to: string; cells: { count: number; single: T | null }[] }[] {
  type Cell = { count: number; single: T | null };
  type Row = { from: string; to: string; cells: Cell[] };

  const rows: Row[] = [];
  // Nested maps key the exact ordered string pair: no joined key and no
  // property lookup, so arbitrary strings (including "__proto__") stay distinct.
  const byFrom = new Map<string, Map<string, Row>>();

  for (const [groupIndex, group] of groups.entries()) {
    for (const change of group) {
      const { from, to } = change;

      let byTo = byFrom.get(from);
      if (byTo === undefined) {
        byTo = new Map<string, Row>();
        byFrom.set(from, byTo);
      }

      let row = byTo.get(to);
      if (row === undefined) {
        row = {
          from,
          to,
          cells: Array.from(
            { length: groups.length },
            (): Cell => ({ count: 0, single: null }),
          ),
        };
        byTo.set(to, row);
        rows.push(row);
      }

      const cell = row.cells[groupIndex];
      cell.count += 1;
      cell.single = cell.count === 1 ? change : null;
    }
  }

  return rows;
}

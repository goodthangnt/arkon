/** Which documents are ticked. Always a fixed set of ids, never "whatever the filter finds". */

export type SelectedDocument = { id: string; title: string; status: string };
export type Selection = ReadonlyMap<string, SelectedDocument>;
type Row = SelectedDocument & { can_edit: boolean };

export const NOTHING_SELECTED: Selection = new Map();

const pick = ({ id, title, status }: SelectedDocument): SelectedDocument => ({ id, title, status });

export const selectionOf = (documents: readonly SelectedDocument[]): Selection =>
  new Map(documents.map((d) => [d.id, pick(d)]));

/** Ticks or clears these rows. Rows that the person may not change are never ticked. */
export function withRows(selection: Selection, rows: readonly Row[], ticked: boolean): Selection {
  const next = new Map(selection);
  for (const row of rows) {
    if (ticked && row.can_edit) next.set(row.id, pick(row));
    else next.delete(row.id);
  }
  return next;
}

export function without(selection: Selection, ids: Iterable<string>): Selection {
  const next = new Map(selection);
  for (const id of ids) next.delete(id);
  return next;
}

/** State of the checkbox above the rows of one page. */
export function pageState(selection: Selection, rows: readonly Row[]): "none" | "some" | "all" {
  const editable = rows.filter((r) => r.can_edit);
  const ticked = editable.filter((r) => selection.has(r.id)).length;
  if (ticked === 0) return "none";
  return ticked === editable.length ? "all" : "some";
}

/** Takes over the news about the rows on the screen. Other documents stay; the server checks them. */
export function refreshed(selection: Selection, rows: readonly Row[]): Selection {
  const changed = rows.filter((row) => {
    const known = selection.get(row.id);
    return known && (!row.can_edit || known.status !== row.status || known.title !== row.title);
  });
  return changed.length ? withRows(selection, changed, true) : selection;
}

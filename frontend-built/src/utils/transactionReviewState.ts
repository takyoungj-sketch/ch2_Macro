export function toggleTransactionReview(
  ids: ReadonlySet<number>,
  id: number,
): Set<number> {
  const next = new Set(ids);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  return next;
}

export function nextSelectedTransactionId(
  currentId: number | null,
  clickedId: number,
): number | null {
  return currentId === clickedId ? null : clickedId;
}

export function filterReviewedTransactions<T extends { id: number }>(
  items: readonly T[],
  reviewedIds: ReadonlySet<number>,
  reviewedOnly: boolean,
): T[] {
  return reviewedOnly ? items.filter((item) => reviewedIds.has(item.id)) : [...items];
}

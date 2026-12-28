/** Immutable drafts in last-edit order, bounded independently of history size. */
export function updateDraft<T>(
  current: ReadonlyMap<string, T>,
  id: string,
  newValue: T | null,
  capacity: number,
): ReadonlyMap<string, T> {
  if (!Number.isSafeInteger(capacity) || capacity < 1) {
    throw new RangeError('capacity must be a positive safe integer');
  }
  if (newValue === null && !current.has(id) && current.size <= capacity) {
    return current;
  }
  const next = new Map(current);
  next.delete(id);
  if (newValue !== null) next.set(id, newValue);
  while (next.size > capacity) {
    const oldest = next.keys().next();
    if (oldest.done) break;
    next.delete(oldest.value);
  }
  return next;
}

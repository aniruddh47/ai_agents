export interface FuzzyMatch<T = string> {
  item: T;
  score: number;
  indices: number[];
}

/** Small, deterministic fuzzy matcher used by Quick Open and the command palette. */
export function fuzzyMatch<T>(query: string, value: string, item: T): FuzzyMatch<T> | null {
  const needle = query.trim().toLowerCase();
  const haystack = value.toLowerCase();
  if (!needle) return { item, score: 0, indices: [] };
  let cursor = 0;
  const indices: number[] = [];
  for (const character of needle) {
    const found = haystack.indexOf(character, cursor);
    if (found === -1) return null;
    indices.push(found);
    cursor = found + 1;
  }
  let score = indices.length * 10;
  for (let index = 0; index < indices.length; index += 1) {
    if (index === 0 && indices[index] === 0) score += 30;
    if (index > 0 && indices[index] === indices[index - 1] + 1) score += 8;
    if (indices[index] === haystack.lastIndexOf("/", indices[index]) + 1) score += 12;
  }
  score -= indices[indices.length - 1] ?? 0;
  return { item, score, indices };
}

export function rankFuzzy<T>(items: T[], query: string, label: (item: T) => string): T[] {
  return items
    .map((item, order) => ({ match: fuzzyMatch(query, label(item), item), order }))
    .filter((entry): entry is { match: FuzzyMatch<T>; order: number } => entry.match !== null)
    .sort((left, right) => right.match.score - left.match.score || left.order - right.order)
    .map((entry) => entry.match.item);
}

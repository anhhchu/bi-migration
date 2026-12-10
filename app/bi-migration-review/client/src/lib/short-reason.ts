/**
 * A reason short enough for a card: its first sentence, ended before the details that follow a colon, semicolon, or
 * bracket (table names, lists), and cut at a word near `limit` characters. `cut` tells whether anything was left
 * out, so the card can offer the full text.
 */
export function shortReason(text: string, limit = 200): { short: string; cut: boolean } {
  const full = text.trim().replace(/\s+/g, ' ');
  let first = full.split(/(?<=[.!?])\s+(?=[A-Z])/)[0] ?? full;
  const details = first.search(/[:;]| \(/);
  if (details >= 25) first = `${first.slice(0, details)}.`;
  if (first.length <= limit) return { short: first, cut: first.length < full.length };
  const end = first.lastIndexOf(' ', limit);
  return { short: `${first.slice(0, end > limit / 2 ? end : limit).replace(/[,;:]$/, '')}…`, cut: true };
}

/** Names in a sentence: "A", "A and B", "A, B and C", or "A, B and 2 more". */
export function nameList(names: string[], shown = 3): string {
  if (names.length <= 1) return names[0] ?? '';
  if (names.length > shown) return `${names.slice(0, shown - 1).join(', ')} and ${names.length - shown + 1} more`;
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

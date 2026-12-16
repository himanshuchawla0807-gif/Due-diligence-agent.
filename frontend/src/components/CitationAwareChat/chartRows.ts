export function chartRows(table: string) {
  const rows = table.trim().split(/\r?\n/).filter(row => row.includes('|'));
  // The first two rows are the Markdown header and its alignment markers.
  return rows.slice(2).flatMap(row => {
    const [label, cell] = row.trim().replace(/^\|/, '').split(/(?<!\\)\|/);
    const name = label.replace(/\\\|/g, '|').replace(/\*\*/g, '').trim();
    const original = cell?.replace(/\[CIT:\d+\]/g, '').replace(/\*\*/g, '').trim();
    if (!name || !original) return [];

    // Parse one quantity only. Never combine digits from ranges, prose or references.
    const accounting = original.startsWith('(') && original.endsWith(')');
    const quantity = accounting ? original.slice(1, -1).trim() : original;
    const match = quantity.match(/^([+-]?)[$€£₹]?\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)\s*%?$/);
    if (!match || (accounting && match[1])) return [];
    const value = Number(match[2].replace(/,/g, '')) * (accounting || match[1] === '-' ? -1 : 1);
    return Number.isFinite(value) ? [{ name, value, original }] : [];
  });
}

// A report can contain several charts. Only read the table immediately above a placeholder.
export function precedingChartRows(content: string, position: number) {
  const lines = content.slice(0, position).trimEnd().split(/\r?\n/);
  let start = lines.length;
  while (start > 0 && lines[start - 1].includes('|')) start--;
  const separator = lines[start + 1]?.trim().replace(/^\||\|$/g, '').split('|');
  if (!separator || separator.length < 2 || !separator.every(cell => /^:?-{3,}:?$/.test(cell.trim()))) {
    return [];
  }
  return chartRows(lines.slice(start).join('\n'));
}

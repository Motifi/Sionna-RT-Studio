export type CsvCell = string | number | null | undefined;

export function csvRow(cells: CsvCell[]) {
  return cells.map(value => {
    if (typeof value === 'number') return Number.isFinite(value) ? String(value) : '';
    if (!value) return '';
    // Device labels and IDs come from editable projects. Keep spreadsheet
    // formula prefixes inert without modifying numeric measurement cells.
    const text = /^\s*[=+\-@]|^[\t\r\n]/.test(value) ? "'" + value : value;
    return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
  }).join(',');
}

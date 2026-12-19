export type QueryCell = string | number | null;
export interface QueryResult {
  columns: string[];
  rows: QueryCell[][];
  row_count: number;
  row_limit: number;
  truncated: boolean;
  truncation_reason: 'row_limit' | 'size_limit' | null;
  elapsed_ms: number;
}

export function displayCell(value: QueryCell): string {
  return value === null ? 'NULL' : String(value);
}

export function resultRows(
  rows: QueryCell[][],
  filter: string,
  column: number | null,
  ascending: boolean,
): QueryCell[][] {
  const needle = filter.trim().toLocaleLowerCase();
  const filtered = rows.filter(
    (row) => !needle || row.some((cell) => displayCell(cell).toLocaleLowerCase().includes(needle)),
  );
  if (column === null) return filtered;
  return filtered.sort((a, b) => {
    const left = a[column],
      right = b[column];
    const compared =
      left === right
        ? 0
        : left === null
          ? -1
          : right === null
            ? 1
            : typeof left === 'number' && typeof right === 'number'
              ? left - right
              : String(left).localeCompare(String(right), 'ru', { numeric: true });
    return ascending ? compared : -compared;
  });
}

export function resultCsv(columns: string[], rows: QueryCell[][]): string {
  const cell = (value: QueryCell): string => {
    let text = value === null ? '' : String(value);
    // Keep text cells from becoming spreadsheet formulas when opened in Excel.
    if (typeof value === 'string' && /^[\t\r\n ]*[=+\-@]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  };
  return '\uFEFF' + [columns, ...rows].map((row) => row.map(cell).join(',')).join('\r\n') + '\r\n';
}

type Saved = {
  key: string;
  vote_hash?: string;
  action: string;
  issue: string;
  combined?: unknown[];
  proposal: { redundant?: boolean } | null;
};

// A file can only tick checkboxes for unchanged, standalone approval votes.
// Every actual write still requires the server's separate selection rehearsal.
export function matchApprovals(value: unknown, rows: Saved[]) {
  const input = value as { format?: string; approvals?: { key: string; vote_hash: string }[] };
  if (
    input?.format !== 'ruslex-approvals-v1' ||
    !Array.isArray(input.approvals) ||
    !input.approvals.length ||
    input.approvals.length > 2000
  )
    throw Error('Choose a RusLex approval list.');
  const live = new Map(rows.map((row) => [row.key, row]));
  const seen = new Set<string>();
  const matched: string[] = [],
    skipped: string[] = [];
  for (const item of input.approvals) {
    if (
      !item ||
      typeof item.key !== 'string' ||
      !/^[\w-]{1,64}:\d+$/.test(item.key) ||
      typeof item.vote_hash !== 'string' ||
      !/^[a-f0-9]{64}$/.test(item.vote_hash) ||
      seen.has(item.key)
    )
      throw Error('Invalid or repeated approval list entry.');
    seen.add(item.key);
    const row = live.get(item.key);
    if (
      row &&
      row.action === 'approve' &&
      !row.issue &&
      row.vote_hash === item.vote_hash &&
      !row.combined?.length &&
      !row.proposal?.redundant
    )
      matched.push(row.key);
    else skipped.push(item.key);
  }
  return { matched, skipped };
}

export function downloadReview(prefix: string, report: unknown) {
  const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = prefix + '-' + new Date().toISOString().slice(0, 10) + '.json';
  link.click();
  setTimeout(URL.revokeObjectURL.bind(URL, link.href), 1000);
}

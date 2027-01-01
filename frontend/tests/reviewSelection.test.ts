import { expect, it } from 'vitest';
import { matchApprovals } from '../src/lib/reviewSelection';

it('imports only unchanged individual approvals and refuses repeated keys', () => {
  const approvals = Array.from({ length: 7 }, (_, id) => ({
    key: 'm1_astra_families_01:' + id,
    vote_hash: 'a'.repeat(64),
  }));
  const list = { format: 'ruslex-approvals-v1', approvals };
  const row = { action: 'approve', issue: '', proposal: null };
  const rows = [
    { ...row, ...approvals[0] },
    { ...row, ...approvals[1], action: 'reject' },
    { ...row, ...approvals[2], issue: 'cycle' },
    { ...row, ...approvals[3], vote_hash: 'b'.repeat(64) },
    { ...row, ...approvals[4], combined: [{}] },
    { ...row, ...approvals[5], proposal: { redundant: true } },
  ];
  expect(matchApprovals(list, rows)).toEqual({
    matched: [approvals[0].key],
    skipped: approvals.slice(1).map((r) => r.key),
  });
  approvals.push(approvals[0]);
  expect(() => matchApprovals(list, rows)).toThrow(/repeated/);
  expect(() => matchApprovals({}, rows)).toThrow(/list/);
});

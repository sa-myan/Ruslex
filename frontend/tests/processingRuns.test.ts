import { describe, expect, it } from 'vitest';
import { groupRuns, runProgress, runState, type ProcessingRun } from '../src/lib/processingRuns';

const fixture = (
  id: string,
  state: string,
  overrides: Partial<ProcessingRun> = {},
): ProcessingRun => ({
  id,
  state,
  task: 'Word families',
  workspace: 'audit',
  model: 'openai/model',
  completed: 760,
  total: 2904,
  stage: 'word-families',
  updated_at: 1,
  retry_at: null,
  events: [],
  next: null,
  ...overrides,
});

describe('processing runs', () => {
  it('groups resumed jobs and keeps older active jobs visible', () => {
    const runs = [
      fixture('01', 'failed'),
      fixture('03', 'running'),
      fixture('02', 'paused'),
      fixture('04', 'waiting', { workspace: 'another' }),
      fixture('00', 'running'),
    ];
    const groups = groupRuns(runs);
    expect(groups.active.map((r) => r.id)).toEqual(['04', '03', '00']);
    expect(groups.history.map((r) => r.id)).toEqual(['02', '01']);
    expect(groups.recent).toEqual([]);
  });
  it('shows saved totals, including empty and unknown totals, without overstating progress', () => {
    expect(runProgress(fixture('1', 'running'))).toEqual({
      completed: 760,
      total: 2904,
      remaining: 2144,
      percent: 26,
    });
    expect(runProgress(fixture('1', 'completed', { completed: 0, total: 0 }))?.percent).toBe(100);
    expect(runProgress(fixture('1', 'running', { total: null }))).toBeNull();
    expect(runProgress(fixture('1', 'running', { completed: 999, total: 1000 }))?.percent).toBe(99);
    expect(runState('completed').label).toBe('Run completed');
  });
});

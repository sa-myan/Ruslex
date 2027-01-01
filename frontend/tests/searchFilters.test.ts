import { describe, expect, it } from 'vitest';
import { effectiveReviewStatus } from '../src/lib/searchFilters';

describe('dictionary visibility', () => {
  it('never requests hidden words without review permission', () => {
    expect(effectiveReviewStatus(false, 'hidden')).toBe('visible');
    expect(effectiveReviewStatus(false, 'all')).toBe('visible');
    expect(effectiveReviewStatus(false, 'followup')).toBe('visible');
  });

  it('allows review filters only with review permission', () => {
    expect(effectiveReviewStatus(true, 'hidden')).toBe('visible');
    expect(effectiveReviewStatus(true, 'all')).toBe('all');
  });
});

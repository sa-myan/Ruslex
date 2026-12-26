/** Security rule: ordinary browsing must never ask for hidden entries. */
export function effectiveReviewStatus(canReview: boolean, selectedStatus: string): string {
  return canReview && selectedStatus !== 'hidden' ? selectedStatus : 'visible';
}

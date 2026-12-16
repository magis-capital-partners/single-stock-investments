// The same four bands are used in the dashboard replay and the NY4 policy.
// The collector can describe a candidate but has no order authority.
export const SCORE_BANDS = Object.freeze([
  [0, 1], [50, 1.25], [60, 1.5], [70, 2],
].map(Object.freeze));

export function scoreMultiplier(score) {
  if (!Number.isFinite(score) || score < 0 || score > 100) return null;
  return SCORE_BANDS.findLast(([floor]) => score >= floor)[1];
}

export const SCREEN = Object.freeze({
  id: 'reverse_split_live.v2',
  score_method: 'as_filed_annual_or_matched_fiscal_ytd.v3',
  minimum_ordinal: 2, minimum_score: 0, minimum_signals: 3, max_period_age_days: 200,
  holding_sessions: 5, timing: 'observed_announcement_time',
  research_only: true, authority: 'none',
});

export function usableFinancials(f, day) {
  if (f?.status !== 'scored' || scoreMultiplier(f.score) === null ||
      !Number.isInteger(f.signal_count) || f.signal_count < SCREEN.minimum_signals ||
      !/^\d{4}-\d{2}-\d{2}$/.test(f.period)) return false;
  const end = Date.parse(f.period);
  const age = (Date.parse(day) - end) / 86400000;
  return age >= 0 && age <= SCREEN.max_period_age_days &&
    new Date(end).toISOString().slice(0, 10) === f.period;
}

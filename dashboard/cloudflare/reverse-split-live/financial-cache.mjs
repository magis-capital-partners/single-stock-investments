// A compact score is reusable while both its financial period and source check are current.
import {DAY, POLICY, etDay} from './core.mjs';
import {financialInputCoverage} from './financial-inputs.mjs';

export const FINANCIAL_CACHE_MAX_AGE_MS = 4 * DAY;
export const PREPARED_FINANCIAL_MAX_AGE_MS = 36 * 3600000;
const digest = /^[a-f0-9]{64}$/;

export function unincorporatedFinancialFiling(saved, cutoff, newerFiling) {
  if (!newerFiling) return null;
  const asOf = Date.parse(cutoff), published = Date.parse(newerFiling.published_at),
    observed = Date.parse(newerFiling.observed_at);
  if (![asOf, published, observed].every(Number.isFinite) || published > asOf || observed > asOf ||
      published < Date.parse(saved?.score?.period) || saved?.accessions?.includes(newerFiling.accession)) return null;
  return newerFiling;
}

export function usableFinancialScore(saved, cutoff, newerFiling, {schema, revision} = {}) {
  if (!saved || saved.schema !== schema || saved.calculation_revision !== revision) return null;
  const score = saved.score;
  if (!score || ![score.source_sha256, score.source_profile_version].some(value => digest.test(value || ''))) return null;
  const asOf = Date.parse(cutoff);
  const computed = Date.parse(saved.computed_at);
  const checked = Date.parse(saved.source_checked_at || score.prepared_at || saved.computed_at);
  if (![asOf, computed, checked].every(Number.isFinite) || checked > computed || computed > asOf) return null;
  if (asOf - checked > (score.prepared_at ? PREPARED_FINANCIAL_MAX_AGE_MS : FINANCIAL_CACHE_MAX_AGE_MS)) return null;
  const age = (Date.parse(etDay(cutoff)) - Date.parse(score.period)) / DAY;
  const reviewedGap = !score.period && score.score === null && score.disclosure_gaps?.length > 0;
  if (!reviewedGap && (!Number.isFinite(age) || age < 0 || age > POLICY.max_period_age_days)) return null;
  if (unincorporatedFinancialFiling(saved,cutoff,newerFiling)) return null;
  const coverage = score.inputs ? {} : financialInputCoverage(score);
  return {...score, ...coverage, cutoff, financial_cache: {computed_at: saved.computed_at,
    source_checked_at: new Date(checked).toISOString()}};
}

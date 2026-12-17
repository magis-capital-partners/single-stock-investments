// Research-only pressure score. It never supplies a registered strategy score.
import {days, etDay, POLICY} from './core.mjs';
import {inputValue} from './financial-inputs.mjs';

export const PRE_REVENUE_SHADOW_POLICY = 'pre_revenue_liquidity.v1';
const PERIODIC = /^(?:10-[KQ]|20-F|40-F)(?:\/A)?$/i;
const namespaces = ['us-gaap','ifrs-full'];
const finite = Number.isFinite;
const zeroPressureRunwayMonths = 18;
const critical = (ratio, low, high) => Math.min(1, Math.max(0,(ratio-low)/(high-low)));
const evidence = row => row && ({accession:row.accn,tag:row.tag,filed:row.filed,start:row.start||null,end:row.end,value:row.val});

function filedRows(raw, tags, unit, cutoff) {
  const day = etDay(cutoff);
  return namespaces.flatMap(namespace => tags.flatMap((tag, rank) =>
    (raw.facts?.[namespace]?.[tag]?.units?.[unit] || [])
      .filter(row => PERIODIC.test(row.form || '') && row.filed < day && row.end <= day && finite(row.val) &&
        /^\d{10}-\d{2}-\d{6}$/.test(row.accn || ''))
      .map(row => ({...row,tag:namespace+':'+tag,rank}))));
}

function latestBalance(raw, tags, currency, cutoff, period) {
  return filedRows(raw,tags,currency,cutoff).filter(row => !row.start && row.end===period)
    .sort((a,b) => b.filed.localeCompare(a.filed)||a.rank-b.rank)[0];
}

function sameFilingShares(raw, cutoff, period) {
  const rows = filedRows(raw,['WeightedAverageNumberOfSharesOutstandingBasic','WeightedAverageShares'], 'shares',cutoff)
    .filter(row => row.start && row.val>0);
  const latest = rows.filter(row => row.end===period).sort((a,b) =>
    b.filed.localeCompare(a.filed)||a.rank-b.rank||days(b.start,b.end)-days(a.start,a.end));
  for (const current of latest) {
    const prior=rows.find(row=>row.accn===current.accn&&row.tag===current.tag&&days(row.end,current.end)>=350&&
      days(row.end,current.end)<=380&&Math.abs(days(row.start,row.end)-days(current.start,current.end))<=7);
    if (prior) return {growth:current.val/prior.val-1, current:evidence(current), prior:evidence(prior)};
  }
  return null;
}

function signal(value, pressure, inputs) {
  return {...inputValue(value), pressure:finite(pressure)?pressure:null, inputs};
}

export function preRevenueShadow(raw, financials, disclosure, cutoff) {
  const base = {policy_id:PRE_REVENUE_SHADOW_POLICY, research_only:true, authority:'none',
    period:financials.period||null, evaluated_at:cutoff, score:null, components:{}};
  const revenue=financials.flows?.revenues, priorRevenue=financials.prior?.revenues;
  if (revenue>0 || priorRevenue>0) return {...base,status:'not_applicable',reason:'reported_revenue'};
  if (!disclosure && !(revenue===0 && priorRevenue===0)) return {...base,status:'pre_revenue_unverified'};
  const confirmed = {...base,pre_revenue_basis:disclosure || {kind:'verified_zero_in_both_periods'}};
  const age=financials.period?(Date.parse(etDay(cutoff))-Date.parse(financials.period))/86400000:Infinity;
  if (age<0 || age>POLICY.max_period_age_days || !financials.currency) return {...confirmed,status:'stale_or_missing_period'};

  const period=financials.period,currency=financials.currency;
  const investments=latestBalance(raw,['ShortTermInvestments','MarketableSecuritiesCurrent'],currency,cutoff,period);
  const totalLiabilities=latestBalance(raw,['Liabilities'],currency,cutoff,period);
  const cashAndEquivalents=financials.evidence?.find(row=>!row.start&&row.end===period&&row.val===financials.balances?.cash&&
    /:(?:CashAndCashEquivalents|CashAndCashEquivalentsAtCarryingValue)$/.test(row.tag||''));
  const cash=cashAndEquivalents||latestBalance(raw,['Cash'],currency,cutoff,period);
  const assets=financials.evidence?.find(row=>!row.start&&row.end===period&&row.val===financials.balances?.total_assets&&
    /:Assets$/.test(row.tag||''));
  const burn=financials.flows?.cfo;
  const shareChange=sameFilingShares(raw,cutoff,period);
  const cashOnlyMonths=finite(cash?.val)&&cash.val>=0&&burn<0?12*cash.val/-burn:null;
  const runwayMonths=cashAndEquivalents&&cashOnlyMonths!==null&&finite(investments?.val)&&investments.val>=0
    ? 12*(cash.val+investments.val)/-burn : null;
  const runway=signal(runwayMonths,runwayMonths===null?null:critical(runwayMonths,zeroPressureRunwayMonths,6),{
    cash:evidence(cash)??null,short_term_investments:evidence(investments)??null,
    ttm_operating_cash_flow:inputValue(burn),cash_only_months:cashOnlyMonths});
  // Additional liquid assets cannot change a zero-pressure result once reported cash reaches the cap.
  if(runwayMonths===null&&cashOnlyMonths>=zeroPressureRunwayMonths&&!(investments?.val<0)){
    runway.status='verified_lower_bound';
    runway.pressure=0;
  }
  const liabilitiesRatio=assets?.val>0&&finite(totalLiabilities?.val)&&totalLiabilities.val>=0
    ? totalLiabilities.val/assets.val : null;
  const components={
    reported_liquidity_runway:runway,
    liabilities_to_assets:signal(liabilitiesRatio,liabilitiesRatio===null?null:critical(liabilitiesRatio,.10,.50),{
      liabilities:evidence(totalLiabilities),assets:evidence(assets)}),
    comparable_basic_share_growth:signal(shareChange?.growth,shareChange?critical(shareChange.growth,0,.25):null,shareChange),
  };
  if (finite(burn)&&burn>=0) {
    components.reported_liquidity_runway.status='not_applicable';
    components.reported_liquidity_runway.reason='nonnegative_operating_cash_flow';
    return {...confirmed,status:'not_applicable',reason:'nonnegative_operating_cash_flow',components};
  }
  if (assets?.val===0) components.liabilities_to_assets.status='invalid_denominator';
  const pressures=Object.values(components).map(row=>row.pressure);
  const score=pressures.every(finite)?Math.round(1000*pressures.reduce((sum,value)=>sum+value,0)/3)/10:null;
  return {...confirmed,status:score===null?'insufficient_inputs':'scored',score,components};
}

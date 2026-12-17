// Input provenance and applicability for the registered financial factors.
const finite = Number.isFinite;
const dependencies = {
  accrual_ratio: ['net_income', 'cfo', 'total_assets'],
  profit_without_cash: ['net_income', 'cfo', 'total_assets'],
  cash_burn: ['cfo', 'cash'],
  leverage: ['long_term_debt', 'total_assets'],
  revenue_turn: ['revenues', 'revenues_prior_ttm'],
  margin_trend: ['revenues', 'operating_income', 'revenues_prior_ttm', 'operating_income_prior_ttm'],
};

export function inputValue(value, unavailable = 'not_recovered') {
  return finite(value)
    ? {status: value === 0 ? 'reported_zero' : 'verified', value}
    : {status: unavailable, value: null};
}

export function financialInputCoverage({flows = {}, balances = {}, prior = {}, signals = {}}, {preRevenue = false} = {}) {
  const inputs = {};
  for (const name of ['revenues', 'net_income', 'operating_income', 'cfo']) {
    inputs[name] = inputValue(flows[name]);
  }
  for (const name of ['cash', 'total_assets', 'stockholders_equity', 'long_term_debt', 'current_debt']) {
    inputs[name] = inputValue(balances[name]);
  }
  inputs.revenues_prior_ttm = inputValue(prior.revenues, 'insufficient_history');
  inputs.operating_income_prior_ttm = inputValue(prior.operating_income, 'insufficient_history');

  if (preRevenue) {
    for (const key of ['revenues', 'revenues_prior_ttm']) {
      if (!finite(inputs[key].value)) inputs[key] = {status: 'not_applicable', value: null, reason: 'issuer_disclosed_no_revenue'};
    }
  }
  const components = {};
  for (const [name, needed] of Object.entries(dependencies)) {
    const missing = needed.filter(key => !finite(inputs[key].value));
    let reason = null;
    if (name === 'profit_without_cash' && finite(flows.net_income) && flows.net_income <= 0) reason = 'nonpositive_profit';
    if (name === 'cash_burn' && finite(flows.cfo) && flows.cfo >= 0) reason = 'nonnegative_operating_cash_flow';
    if (name === 'revenue_turn' && (preRevenue || finite(prior.revenues) && prior.revenues <= 0)) reason = 'no_prior_revenue_base';
    if (name === 'margin_trend' && (preRevenue || flows.revenues === 0 || prior.revenues === 0)) reason = 'no_revenue_denominator';
    const status = signals[name] ? 'calculated' : reason ? 'not_applicable' : missing.length ? 'missing_inputs' : 'invalid_denominator';
    components[name] = {status, needed, missing: status === 'missing_inputs' ? missing : []};
    if (status === 'not_applicable') components[name].reason = reason;
    if (name === 'leverage' && signals.leverage && !finite(balances.current_debt)) {
      components[name].legacy_current_debt_default = true;
    }
  }
  return {inputs, components};
}

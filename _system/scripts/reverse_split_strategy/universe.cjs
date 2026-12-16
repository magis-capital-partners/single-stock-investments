'use strict';
// Recover earlier, source-bound disclosures without using trade outcomes.
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {nyClock} = require('../short_framework/adapters.cjs');
const {scoreMultiplier} = require('../../../dashboard/cloudflare/reverse-split-live/repeat-score.mjs');
const snapshot = '206182df348eda4ad81692e37fc1b1c4c62969ab';
const sessionDay = new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'});
const read = f => JSON.parse(fs.readFileSync(f,'utf8'));
const eventKey = (issuer, date) => issuer + '/' + date;
const local = path.resolve(__dirname,'../../data/reverse_splits/local');
const archive = path.join(local,'third_plus_signal_study/announcement_full_v8');
const inputs = {
  actions: path.join(archive,'primary_actions.local.json'),
  requests: path.join(archive,'score_requests.json'),
  scores: path.join(archive,'scores.json'),
  features: path.join(local,'sizing_timing_study_20261029/features.local.json'),
  events: path.join(local,'profit_program/20261022_v1/effective_events.local.json'),
};

function disclosures(ctx) {
  const schedules = JSON.parse(execFileSync('python', ['-B', path.join(__dirname,'disclosures.py'),snapshot],
    {encoding:'utf8',maxBuffer:8*1024*1024}));
  const scores = read(inputs.scores).rows;
  const requests = new Map(read(inputs.requests).map(r=>[r.cik+'|'+r.day,Date.parse(r.at)]));
  const actions = Map.groupBy(read(inputs.actions).ledger,a=>a.accession);
  const out = [];
  for (const s of schedules) {
    const day = s.announced_first_trading_day;
    const i = ctx.prices.index.get(day);
    if (i === undefined || !(Date.parse(s.known_at)+300000 < Date.parse(nyClock(day)))) continue;
    const matches = (actions.get(s.accession)||[]).filter(a =>
      a.issuer===s.issuer && a.ticker===s.ticker && a.ex_date===day);
    if (matches.length!==1) continue;
    const a = matches[0];
    if (a.action_kind!=='common_share_consolidation' || a.date_basis!=='primary_declared_date' ||
        a.paired_distribution || a.unit_scope || !(a.price_factor>1)) continue;
    const freeze = Date.parse(s.feature_freeze_at || s.known_at);
    const key = s.issuer.slice(4)+'|'+sessionDay.format(freeze);
    const f = scores[key];
    const age = (Date.parse(day)-Date.parse(f?.period))/86400000;
    const scored = f?.status==='scored' && scoreMultiplier(f.score)!==null &&
      f.coverage?.signal_count>=3 && requests.get(key)<=freeze && freeze<=Date.parse(s.known_at) &&
      age>=0 && age<=200;
    const factor = ctx.factor(s.ticker,ctx.prices.days[i-1],day);
    const direct = a.symbol_basis!=='cached_CIK_symbol_assumption' && s.stage==='scheduled_action' &&
      s.ratio>0 && s.ratio<1 && Math.abs(a.price_factor*s.ratio-1)<.001 &&
      [day,s.announced_effective_date].includes(s.scheduled);
    out.push({id:s.event_id,issuer:s.issuer,ticker:s.ticker,day,i,event_date:day,
      known_at:s.known_at,source_url:s.source_url,ordinal:Number(s.ordinal),multiple:a.price_factor,
      conflict:!factor||Math.abs(a.price_factor/factor-1)>.001,direct,
      score:scored?f.score:null,scored,score_period:f?.period,signal_count:f?.coverage?.signal_count,
      score_freeze_at:s.feature_freeze_at||s.known_at});
  }
  return out;
}

function expand(ctx, features) {
  const {prices} = ctx;
  const eligible = disclosures(ctx);
  const byAction = Map.groupBy(eligible,r=>eventKey(r.issuer,r.day));
  const retained = ctx.candidates.filter(r=>prices.index.has(r.event_date) &&
    Date.parse(r.known_at)+300000<Date.parse(nyClock(r.event_date)));
  const existing = new Set(retained.map(r=>eventKey(r.issuer,r.event_date)));
  const names = new Map(ctx.candidates.map(r=>[eventKey(r.issuer,r.event_date),r.name]));
  const split = features.filter(r=>r.timing==='split_day').map(r=>{
    const matches=byAction.get(eventKey(r.issuer,r.day))||[];
    if(matches.length!==1 || matches[0].ticker!==r.ticker) return r;
    const a=matches[0];
    if(a.conflict) return {...r,conflict:true};
    return r.scored || !a.scored ? r : {...r,scored:true,score:a.score,score_period:a.score_period,
      signal_count:a.signal_count,score_freeze_at:a.score_freeze_at,recovery:'financials'};
  });
  for (const [key,group] of byAction) {
    const [a] = group;
    if (group.length!==1 || a.ordinal<2 || !a.direct || a.conflict || existing.has(key) ||
        retained.some(r=>r.issuer===a.issuer && Math.abs(prices.index.get(r.event_date)-a.i)<=5)) continue;
    const prior = prices.prior(a.ticker,a.day);
    split.push({...a, timing:'split_day',name:names.get(key)||a.ticker,
      decision_at:nyClock(a.day,'09:25:00'),maturity_index:a.i,entry_price:ctx.auction(a.ticker,a.day).open,
      liquidity_complete:!!prior?.complete,adv_shares:prior?.adv||0,year:a.day.slice(0,4),
      signals:{score60:a.scored?a.score>=60:null},recovery:names.has(key)?'earlier_disclosure':'new_action'});
  }
  // Other clocks retain their own point-in-time history and scores. Never
  // backdate an ordinal, a split-day score or an earlier disclosure.
  const pools = {split_day:split,announcement:features.filter(r=>r.timing==='announcement'),
    post_split:features.filter(r=>r.timing==='post_split')};
  for (const pool of Object.values(pools)) {
    if (new Set(pool.map(r=>r.id)).size!==pool.length) throw Error('Duplicate issuer action');
  }
  return pools;
}
module.exports={expand,inputs,snapshot};

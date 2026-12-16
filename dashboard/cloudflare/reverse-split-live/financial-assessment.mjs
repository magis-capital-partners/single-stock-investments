// Presentation/evidence classification only; never changes a registered gate.
import {SCREEN, scoreMultiplier, usableFinancials} from './repeat-score.mjs';
import {etDay} from './core.mjs';
export function financialAssessment(event){
 const f=event.financials||{},issuer=f.issuer_financials||f,min=event.policy?.minimum_score??SCREEN.minimum_score,needed=event.policy?.minimum_signals??SCREEN.minimum_signals;
 const score=issuer.score,count=issuer.signal_count??Object.keys(issuer.signals||{}).length,excluded=f.status==='instrument_not_in_operating_company_strategy';
 const factors=Object.entries(f.components||{});
 const unavailable_factors=factors.filter(([,value])=>value.status==='missing_inputs').map(([name])=>name);
 const inapplicable_factors=factors.filter(([,value])=>value.status==='not_applicable').map(([name])=>name);
 const base={score:Number.isFinite(score)?score:null,signal_count:count,minimum_score:min,minimum_signals:needed,period:issuer.period||f.period||null,instrument_eligible:!excluded,changes_strategy:false,unavailable_factors,inapplicable_factors};
 if(f.status==='financial_disclosure_pending')return {...base,score:null,status:'missing_data',label:'New financial filing pending',reason:'The verified profile does not yet include the newly observed financial filing.',data_ready:false};
 if(f.status==='financial_source_unavailable')return {...base,score:null,status:'missing_data',label:'Financial source unavailable',reason:'The source lookup failed before a current profile could be verified.',data_ready:false};
 if(scoreMultiplier(score)===null||!Number.isInteger(count)||count<needed||
   (event.policy?.id===SCREEN.id&&!excluded&&(!event.decision_at||!usableFinancials(f,etDay(event.decision_at))))){const gap=f.disclosure_gaps?.at(-1),reason=gap?'Issuer disclosed overdue annual or quarterly filings. No sufficiently fresh supported statements are available in this profile; missing values remain unknown.':issuer.status==='stale_or_missing_period'?`Latest usable period ${base.period||'unknown'} is stale or missing.`:issuer.status==='financial_source_conflict'?'Primary financial sources conflict; review required.':`${count} supported factors; ${needed} are required for a usable score.`;return {...base,status:'missing_data',label:'Financial data needed',reason,disclosure_gap:gap||null,data_ready:false};}
 if(excluded)return {...base,status:'instrument_excluded',label:'Issuer scored; instrument excluded',reason:`Issuer score ${score}; this security type is outside the registered common-share strategy.`,financial_result:score<min?'below_threshold':'meets_threshold',data_ready:true};
 if(score<min)return {...base,status:'financial_rejection',label:'Financial filter not met',reason:`Score ${score} is below ${min}, using ${count} supported factors.`,data_ready:true};
 return {...base,status:'meets_financial_filter',label:'Meets financial filter',reason:'Other announcement, prior-split, quote and broker requirements still apply.',data_ready:true};
}

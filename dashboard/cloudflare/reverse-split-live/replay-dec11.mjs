// Run the same saved inputs against this checkout or another reverse-split-live directory.
import {createHash} from 'node:crypto';
import {readFileSync,readdirSync} from 'node:fs';
import {resolve} from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {gunzipSync} from 'node:zlib';

const local=new URL('./',import.meta.url);
const root=process.argv[2]?pathToFileURL(resolve(process.argv[2])+'/'):local;
const modules=['core','worker','financial-context','financials-io','financials-harvest','operations-publication'];
const [core,worker,context,io,harvest,publication]=await Promise.all(modules.map(name=>import(new URL(name+'.mjs',root))));
const fixtures=new URL('fixtures/dec11/',local);
const metadata=file=>JSON.parse(readFileSync(new URL(file,fixtures)));
function source(file,hash){
  const bytes=gunzipSync(readFileSync(new URL(file,fixtures)));
  if(createHash('sha256').update(bytes).digest('hex')!==hash)throw new Error('Archived body hash mismatch for '+file);
  return bytes;
}
let failures=0;
function check(name,actual,expected){
  const pass=actual===expected;
  console.log(JSON.stringify({name,actual,expected,pass}));
  if(!pass)failures++;
}
for(const notice of metadata('notices.json')){
  const text=worker.filingText(source(notice.file,notice.source_sha256).toString(),{includeCertificates:true});
  const parsed=core.classifyAnnouncement(text,notice);
  check(notice.accession||'AURE wire headline',parsed?.status,notice.expected_status);
}
for(const row of metadata('financials.json')){
  const raw=source(row.accession+'.txt.gz',row.source_sha256);
  const text=worker.filingText(raw.toString()),clock={published_at:row.published_at,observed_at:row.captured_at,publication_clock:'sec_acceptance'};
  const material=context.changesFinancialStatements(row.form,text);
  const queue={jobs:{}};
  harvest.applyFinancialNeed(queue,row.cik,JSON.stringify({...row,...clock,changes_financial_statements:material}));
  check(row.ticker+' financial detection',material,true);
  check(row.ticker+' unseen issuer expedited',queue.jobs[row.cik]?.priority>=1500,true);
  const parsed=await io.extractFiling(raw,{...row,...clock,source_url:row.url,require_table_identity:true});
  if(row.ticker==='PCLA')check('PCLA audited issuer-only FY revenue',parsed.facts.find(r=>r.scope==='issuer_only'&&
    r.metric==='revenues'&&r.end==='2026-09-30')?.value??null,713368000);
  else{
    const {metrics}=core.monetaryFacts({cik:row.cik,verified_metric_facts:parsed.facts},'2026-12-11T14:03:18.000Z');
    check('BUKS same-day accepted 10-Q assets',metrics.total_assets.find(r=>r.end==='2026-10-31')?.val??null,142093000);
  }
}
const ivhi=metadata('session.json').financial_inputs.find(row=>row.ticker==='IVHI');
const facts=JSON.parse(source(ivhi.facts_file,ivhi.source_sha256));
check('IVHI corroborated current cash',core.scoreFundamentals(facts,ivhi.as_of,ivhi.cik).balances.cash??null,0);
const staged=metadata('session.json').publications[0];
let clock=Date.parse(staged.upload_started_at),attempts=0,timeout=15000,visible=false;
const channel=publication.operationsChannel({onOperationsAudit:r=>{
  if(r.event==='publication_visibility_started')timeout=r.timeout_ms;
},EVIDENCE:{put:async key=>{
  if(key===publication.OPERATIONS_STAGING_KEY)clock+=824;
  else if(key!==publication.OPERATIONS_KEY)clock+=5730;
  else if(++attempts===1){clock+=timeout;throw new DOMException('Final-write timeout','TimeoutError');}
  else clock+=7000;
}}},{clock:()=>clock,maxStateAgeMs:75000});
try{
  const {state_at:stateAt,generated_at:generatedAt}=staged;
  visible=(await channel.publish({text:JSON.stringify({state_at:stateAt,generated_at:generatedAt,candidates:[]}),stateAt,generatedAt})).published;
}catch(error){if(error.name!=='TimeoutError')throw error;}
check('final-write timeout recovers within the original budget',visible,true);
const {DatabaseSync}=await import('node:sqlite');
const {localAdapter}=await import(new URL('checkpoint.mjs',root));
const db=new DatabaseSync(':memory:'),messages=[];
try{
  for(const name of readdirSync(new URL('migrations/',root)).filter(n=>n.endsWith('.sql')).sort())
    db.exec(readFileSync(new URL('migrations/'+name,root),'utf8'));
  const env={DB:localAdapter(db),MAX_DISPATCH:1,JOBS:{send:async message=>messages.push(message.id)}};
  const add=db.prepare("INSERT INTO rs_jobs(id,kind,priority,payload,created_at,updated_at) VALUES(?,?,?,'{}',?,?)");
  for(const [id,kind,priority] of [['prior-routine','history_filing',2],['routine-history','history',15],['urgent-IVHI','filing',14]]){
    add.run(id,kind,priority,staged.state_at,staged.state_at);
    if(id==='prior-routine')await worker.dispatch(env,{urgentFilings:false});
  }
  await worker.dispatch(env,{minimumPriority:14,urgentFilings:true});
  check('independent urgent filing dispatch while routine work is held',messages.at(-1),'urgent-IVHI');
}finally{db.close();}
console.log(JSON.stringify({module_directory:fileURLToPath(root),failed:failures}));
process.exitCode=Number(failures>0);

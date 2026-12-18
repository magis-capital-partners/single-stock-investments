(function (global) {
  'use strict';
  const money = n => Number.isFinite(n) ? n.toLocaleString('en-US',{style:'currency',currency:'USD',maximumFractionDigits:0}) : 'Unresolved';
  const labels = {standard:'50% protected fills', low:'25% protected fills', high:'75% protected fills',
    skip:'Skip restricted and unknown', allProtected:'Protect every order · 50%', half:'Half protected quantity · 50%', drag:'Extra 3% protected cost · 50%'};
  const names = {original:'Scored repeats · one slot', repeats:'Expanded repeats · two slots',
    all6k:'Earlier 6-K test · all on split day', unrounded:'Two clocks · before rounding', approved:'Two clocks · whole shares'};
  function attach(root, data) {
    const pick = (name,mode='standard')=>data.find(r=>r.name===name&&r.mode===mode);
    const main=pick('approved');
    const kpi=(label,value)=>'<div><span>'+label+'</span><strong>'+value+'</strong></div>';
    root.innerHTML = '<section class="rsp-wrap"><div class="rsp-top"><div><div class="rsp-label">PORTFOLIO BACKTEST &nbsp; / &nbsp; JAN 2023 – OCT 2026</div>'+
      '<h2>Two entry windows, five sessions</h2></div><span class="rsp-flag">Simulation only</span></div>'+
      '<div class="rsp-rules"><div><b>01 &nbsp; Repeat splits</b><p>Enter during the first minute of adjusted trading.</p></div>'+
      '<div><b>02 &nbsp; First observed splits</b><p>Use the first eligible opening after disclosure. Session five must end before the action. Round down to whole adjusted shares.</p></div>'+
      '<div><b>03 &nbsp; Portfolio</b><p>Two names share $10,000 at entry. One attempt per day. Covers take priority in the last minute of session five.</p></div></div>'+
      '<label class="rsp-scenario">Fill and cost assumptions <select data-rsp-mode>'+
      Object.entries(labels).map(([id,label])=>'<option value="'+id+'">'+label+'</option>').join('')+'</select></label>'+
      '<div data-rsp-summary aria-live="polite"></div>'+
      '<details open><summary>Compare entry rules at 50% protected fills</summary><div class="rsp-scroll"><table><thead><tr>'+
      ['Portfolio','Candidates','Closed','Base net','Stress net','Late covers'].map(k=>'<th scope="col">'+k+'</th>').join('')+'</tr></thead><tbody>'+
      Object.entries(names).map(([id,name])=>{const r=pick(id);return '<tr'+(id==='approved'?' class="rsp-selected"':'')+'><th scope="row">'+name+'</th>'+
        [r.candidates,r.base.closed,money(r.base.net),money(r.stress.net),r.base.late].map(x=>'<td>'+x+'</td>').join('')+'</tr>';}).join('')+
      '</tbody></table></div></details>'+
      '<details><summary>Entry, sizing and exit checks</summary><p>Require evidence before 9:25 a.m. ET. Use a limit from 9:30 until 9:31. Qualifying 6-K or 6-K/A filings with incomplete financials use the smallest tier. A missing score stays blank. Score bands below 50, 50 to below 60, 60 to below 70 and 70+ cap the target at $5,000, $6,250, $7,500 and $10,000. NAV, borrow, liquidity, margin and remaining room can reduce size.</p>'+
      '<p>With confirmed or unknown restrictions or a price warning, require one valid SMART tick above the national best bid, within the sizing ask. A verified clear quote with no warning uses the bid. Limit spread to 1% and borrow APR to 100%. A missed order uses the attempt. No repricing. A 1-for-20 first entry rounds down to a multiple of 20. Partial fills or covers can leave an uneven quantity.</p>'+
      '<p>Entry counts as session one. Emergency exits remain. A late or unresolved cover in live trading requires operator reconciliation. The simulation allows delayed covers at 1% of session volume.</p></details>'+
      '<details><summary>Sources of uncertainty and costs</summary><p>January 3, 2023 through October 12, 2026. Component medians over 20 paired fill paths, with a deterministic skip comparison. Historical sources include split records, archived SEC filings, daily exchange prices and restriction flags. First observed means no documented prior split in the available history. Adjusted trading dates proxy the action boundary when legal dates are absent.</p>'+
      '<p>Base and stress assume 1.72% and 4.25% round-trip execution costs, plus participation costs, fees and annual borrow of 50% and 150% on rounded collateral. The stress rate tests losses beyond the live entry limit. Daily volume and a one-tick price proxy cannot establish a first-minute fill, available borrow, live spread or broker approval. Protected orders halve the simulated session-volume cap. The proposed live rule halves the displayed-depth allowance for protected orders. A 50% fill assumption never dictates live size. Marked equity may exceed the entry ceiling after prices move.</p>'+
      '<p>Use Live trading for the installed policy and actual arm. The comparison below retains the earlier one-name research.</p></details></section>';
    const select=root.querySelector('[data-rsp-mode]');
    function redraw() {
      const row=pick('approved',select.value), b=row.base;
      root.querySelector('[data-rsp-summary]').innerHTML='<div class="rsp-kpi">'+kpi('Eligible events',main.candidates)+kpi('Closed trades',b.closed)+kpi('Base net',money(b.net))+kpi('Stress net',money(row.stress.net))+kpi('Base drawdown',money(b.dd))+'</div>'+
        '<p>Base-case medians include '+b.protected+' protected fills and '+b.missed+' protected misses. '+b.late+' covers ran late. Delays carried '+b.actualCross+' first-time trades into or past the split.</p>';
    }
    select.addEventListener('change',redraw);
    redraw();
  }
  global.ReverseSplitPortfolio={attach};
})(window);

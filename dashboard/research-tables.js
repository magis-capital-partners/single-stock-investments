/* Add consistent, accessible ordering to lazily mounted research tables, including specialist tools. */
(function(g){
  'use strict';
  const D=g.ResearchData;
  const sorts = new Map();
  function cellValue(cell) {
    if(!cell)return {};
    if(cell.hasAttribute('data-order')){const v=cell.dataset.order;return {v:v!==''&&Number.isFinite(+v)?+v:v,u:cell.dataset.unit||''}}
    const control=cell.querySelector('input,select');
    let text=(control?control.value:cell.innerText||cell.textContent||'').trim().split('\n')[0].trim();
    if(!text||/^(?:—|–|-|n\/a|unavailable|unknown|pending|not available|missing)$/i.test(text))return {};
    const year=text.match(/^FY\s*(\d{4})$/i);
    if(year)return {v:Number(year[1])};
    if(/^\d{4}-\d\d(-\d\d)?$|^\w{3,9} \d{1,2}, \d{4}$|^\d{1,2} \w{3,9} \d{4}$/.test(text))return {v:Date.parse(text)};
    const raw=text.replace(/−/g,'-').replace(/,/g,'').replace(/^\((.*)\)$/,'-$1');
    const num=raw.match(/^([+-]?)\s*([A-Z]{3}|[£¥€$])?\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*([kKmMbBtT])?\s*(%|pp|bp|×|x|[A-Z]{3})?$/);
    if(!num)return {v:text};
    return {v:Number(num[3])*(num[1]==='-'?-1:1)*({K:1e3,M:1e6,B:1e9,T:1e12}[num[4]?.toUpperCase()]||1),u:num[2]||num[5]||''};
  }
  function sortTable(table,keys){
    for(const body of table.tBodies){
      // A subtotal, group header or spanning note is a fixed boundary.
      let part=[];
      function flush(anchor){
        const ordered=part.map((tr,i)=>({tr,i,values:keys.map(([k])=>cellValue(tr.cells[k]))}));
        ordered.sort((a,b)=>{
          for(const [n,[,dir]] of keys.entries()){
            const l=a.values[n],r=b.values[n],c=D.compare(l.v,r.v,dir,l.u,r.u);
            if(c)return c;
          }
          return a.i-b.i;
        });
        for(const row of ordered)body.insertBefore(row.tr,anchor);
        part=[];
      }
      for(const tr of Array.from(body.rows)){
        if([...tr.cells].some(c=>c.colSpan>1||c.rowSpan>1)||tr.matches('[data-subtotal],.subtotal,.total'))flush(tr);
        else part.push(tr);
      }
      flush(null);
    }
    for(const th of table.tHead.querySelectorAll('[data-rt-column]')){
      const i=keys.findIndex(([k])=>k===Number(th.dataset.rtColumn));
      th.setAttribute('aria-sort',i===0?(keys[i][1]===1?'ascending':'descending'):'none');
      th.querySelector('.rt-arrow').textContent=i<0?'↕':(keys[i][1]===1?'↑':'↓')+(keys.length>1?i+1:'');
    }
  }
  function enhance(table){
    if(!table||table.id==='research-grid'||table.querySelector('[data-list-sort]')||table.matches('[data-manual-order]'))return;
    if(!table.tHead&&table.rows.length&&Array.from(table.rows[0].cells).every(c=>c.tagName==='TH')){
      table.createTHead().append(table.rows[0]);
    }
    const row=table.tHead?.rows[table.tHead.rows.length-1];
    if(!row||!table.tBodies.length||!row.cells.length||row.querySelector('button,input,select,a,[data-sort]'))return;
    const signature=(table.closest('.rw-panel')?.id||'')+'|'+table.getAttribute('aria-label')+'|'+row.innerText+'|'+[...row.cells].map(x=>x.textContent).join('|');
    let keys=sorts.get(signature)||[];
    if(table.hasAttribute('data-statement')&&row.cells.length>2){
      const group=document.createElement('div');
      group.className='rl-line';
      const reverse=document.createElement('button');
      reverse.type='button';reverse.textContent='Reverse periods';
      reverse.onclick=()=>{
        const count=row.cells.length;
        for(const tr of table.rows){
          if(tr.cells.length===count)tr.append(...Array.from(tr.cells).slice(1).reverse());
        }
        keys=keys.map(([k,d])=>[k?count-k:0,d]);
        for(const th of row.cells)th.dataset.rtColumn=th.cellIndex;
      };
      group.append(reverse);
      table.before(group);
    }
    for(const th of row.cells){
      const index=th.cellIndex;
      if(th.colSpan!==1||!th.textContent.trim())continue;
      th._initialIndex=index;
      th.dataset.rtColumn=index;th.scope='col';
      const button=document.createElement('button'), arrow=document.createElement('span');
      button.type='button';button.className='rt-sort';button.setAttribute('aria-label','Sort by '+th.textContent.trim());
      arrow.className='rt-arrow';arrow.setAttribute('aria-hidden','true');arrow.textContent='↕';
      button.append(...th.childNodes,arrow);th.append(button);
      button.addEventListener('click',e=>{
        e.stopPropagation();
        const i=th.cellIndex;
        const dir=keys.find(([k])=>k===i)?.[1]===1?-1:1;
        keys=e.shiftKey&&keys.length&&keys[0][0]!==i?[keys[0],[i,dir]]:[[i,dir]];
        sorts.set(signature,keys.map(([k,d])=>[row.cells[k]._initialIndex??k,d]));
        sortTable(table,keys);
      });
    }
    if(keys.length)sortTable(table,keys);
  }
  function observe(root){
    const scan=node=>{
      if(node.nodeType!==1)return;
      if(node.matches('table'))enhance(node);
      if(node.matches('thead,tbody'))enhance(node.closest('table'));
      node.querySelectorAll('table').forEach(enhance);
    };
    scan(root);
    const observer=new MutationObserver(records=>{
      for(const rec of records)for(const node of rec.addedNodes)scan(node);
    });
    observer.observe(root,{childList:true,subtree:true});
    return observer;
  }
  g.ResearchTables={observe,enhance,cellValue};
})(window);

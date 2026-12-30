(() => {
 const panel=document.querySelector('#regional-market'),dock=document.querySelector('#open-market');
 const esc=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
 const num=v=>v==null?'—':Number(v).toLocaleString('en-US');
 const icon=g=>`<svg class="ico" aria-hidden="true"><use href="#i-${g.replaceAll(' ','-')}"/></svg>`;
 const tabs=['Market','My orders','Markets'];
 let data,region,good,tab=0,draft=null,busy=false,seenTurn;
 const button=(text,act,key='',cls='')=>`<button type="button" class="${cls}" data-do="${act}" data-k="${esc(key)}">${text}</button>`;
 const empty=text=>`<p class="bm-empty">${text}</p>`;
 const options=(arr,val)=>arr.map(([key,label])=>`<option value="${esc(key)}" ${val===key?'selected':''}>${esc(label)}</option>`).join('');
 const regionList=()=>Object.keys(data.access).sort((a,b)=>data.access[a][0]-data.access[b][0]);
 const visible=(r,g)=>data.orders.filter(o=>o.board===r&&o.resource===g);
 function book(r,g){
   const a=visible(r,g),b=a.filter(o=>o.side==='buy'),s=a.filter(o=>o.side==='sell');
   const quantity=list=>list.reduce((t,o)=>t+o.amount,0);
   return {supply:quantity(s),demand:quantity(b),bid:b.length?Math.max(...b.map(o=>o.price)):null,ask:s.length?Math.min(...s.map(o=>o.price)):null,...data.prices[r][g]};
 }
 const orderLine=(o,mine=false)=>`<div class="bm-line">
   <div><strong>${mine?esc(o.resource)+' · '+esc(o.board):'House '+esc(o.owner)}</strong>
   <small>${esc(o.place)} · ${o.duration?'Weekly · '+o.duration+'w':'One time'} · ${o.left}w left</small></div>
   <div>${num(o.amount)} units<small class="bm-gold">${num(o.price)} gold / 100</small></div>
   ${o.owner===data.name?button('Edit','edit',o._id):button(o.side==='buy'?'Sell':'Buy','fill',o._id)}
   ${mine?button('Withdraw','remove',o._id):''}</div>`;
 function market(){
   return `<div class="bm-split"><section>
    <div class="bm-label">Goods <small>Prices in gold per 100</small></div>
    <div class="bm-grid bm-head" title="Bid is the highest buying price. Ask is the lowest selling price. Only paid shipments set the average. A dash means no price yet."><span>Resource</span><span>Supply</span><span>Demand</span><span>Bid</span><span>Ask</span><span>13w avg</span></div>
    ${data.goods.map(g=>{
      const q=book(region,g);
      return button(`<span>${icon(g)} ${esc(g)}</span><span>${num(q.supply)}</span><span>${num(q.demand)}</span><span class="bm-green">${num(q.bid)}</span><span class="bm-gold">${num(q.ask)}</span><span>${num(q.recent)}</span>`,'good',g,'bm-grid '+(good===g?'on':''));
    }).join('')}
    ${detail()}
   </section><section>${draft?editor():listings()}</section></div>`;
 }
 function detail(){
   const info=book(region,good);
   const delta=info.previous&&info.recent?Math.round(100*(info.recent-info.previous)/info.previous):null;
   const series=info.series,top=Math.max(1,...series);
   return `<div class="bm-title">${icon(good)} ${esc(good)}</div>
   <div class="bm-stats">${[['Last paid',num(info.last)],['52w average',num(info.year)],['Traded this week',num(info.volume)],['13w change',delta===null?'—':(delta>0?'+':'')+delta+'%']].map(([k,v])=>`<div>${k}<strong>${v}</strong></div>`).join('')}</div>
   ${info.year?`<div class="bm-chart">${series.map((p,i)=>`<span title="${52-i*4}–${49-i*4} weeks back · ${num(p)}"><i style="height:${p?100*p/top:0}%"></i></span>`).join('')}</div><small>52 weeks ago · Average price every four weeks · Now</small>`:empty('No paid shipments here in the last 52 weeks.')}
   `;
 }
 function listings(){
   const orders=visible(region,good);
   return `<div class="bm-books">${['sell','buy'].map(side=>{
     const rows=orders.filter(o=>o.side===side).sort((a,b)=>(side==='buy'?-1:1)*(a.price-b.price));
     return `<section><div class="bm-label">${side==='sell'?'For sale':'Wanted'} · ${esc(good)} <small>${rows.length} listing${rows.length===1?"":"s"}</small></div><div class="bm-list">${rows.map(o=>orderLine(o)).join('')||empty('No open orders.') }</div></section>`;
   }).join('')}</div>`;
 }
 function editor(){
   const d=draft,fill=d.action==='fill',buy=d.side==='buy';
   return `<form id="bm-form"><div class="bm-title">${icon(good)} ${buy?'Buy':'Sell'} ${esc(good)} ${button('Back','back')}</div>
    <p>${fill?'Trade with House '+esc(d.owner)+' · '+esc(d.place):esc(region)+' · '+(buy?'Maximum bid':'Minimum ask')}</p>
    <label>${buy?'Receiving':'Supplying'} settlement<select name="town">${options(data.towns.map(t=>[t.id,t.name+' · '+num(t.stock[good]||0)+' stored']),d.town)}</select></label>
    <div class="bm-fields">
      <label>Units per shipment<input required name="amount" type="number" min="100" step="100" ${fill?'max="'+d.amount+'"':''} value="${d.amount}"></label>
      <label>Gold per 100<input required name="price" type="number" min="1" ${fill?'readonly':''} value="${d.price||''}" placeholder="Your price"></label>
      <label>Frequency<select name="freq" ${fill?'disabled':''}>${options([['once','One time'],['weekly','Weekly']],d.duration?'weekly':'once')}</select></label>
      <label id="bm-term">Contract weeks<input name="duration" type="number" min="10" max="52" required value="${d.duration||26}" ${fill?'readonly':''}></label>
      ${fill?'':`<label>Listing weeks<input name="ttl" type="number" required min="1" max="52" value="${d.left||12}"></label>`}
    </div>
    <div class="bm-total"></div><p id="bm-route"></p>
    <p class="bm-hint">The seller provides transport. Gold is paid at departure. Orders can fill in lots of 100 across several houses. Weekly contracts ship again when the carrier returns.</p>
    <button type="submit" class="bm-primary">${fill?'Trade now':d.action==='edit'?'Save changes':'Post '+d.side+' order'}</button></form>`;
 }
 let previewTimer,seq=0;
 function total(){
   const f=panel.querySelector('form');if(!f)return;
   const fields=f.elements,weekly=fields.freq.value==='weekly';
   f.querySelector('#bm-term').hidden=!weekly;
   fields.duration.disabled=!weekly;
   f.querySelector('.bm-total').textContent=num(Math.ceil(fields.amount.value*fields.price.value/100))+' gold per shipment';
   if(draft.action!=="fill")return;
   const route=f.querySelector('#bm-route'),submit=f.querySelector('[type=submit]');
   clearTimeout(previewTimer);const id=++seq;
   submit.disabled=true;
   if(!f.checkValidity()){route.textContent='Enter a valid shipment size.';return;}
   route.textContent='Checking transport...';
   const body=new URLSearchParams(new FormData(f));
   body.set('action','preview');body.set('id',draft._id);
   previewTimer=setTimeout(async()=>{
     try{
       const res=await fetch('/api/regional-market',{method:'POST',body,headers:{'X-Campaign':document.body.dataset.world}});
       const p=await res.json();
       if(id!==seq)return;
       if(!res.ok)throw Error(p.error);
       route.textContent=(p.ships?p.ships+' trade ships':p.mounts+' mounts')+' · Arrives in '+p.arrival+'w · Home in '+p.back+'w';
       f.querySelector('.bm-total').textContent=num(p.amount)+' units for '+num(p.gold)+' gold per shipment';
       submit.disabled=false;
     }catch(e){if(id===seq)route.textContent=e.message;}
   },180);
 }
 function list(){
   if(tab===1){
     const mine=data.orders.filter(o=>o.owner===data.name);
     return `<div class="bm-title bm-create"><select id="bm-product" aria-label="Order resource">${options(data.goods.map(g=>[g,g]),good)}</select>${button('Buy order','buy','','bm-primary')}${button('Sell order','sell')}</div>`+['buy','sell'].map(s=>`<div class="bm-label">${s==='buy'?'Buying':'Selling'}</div>`+(mine.filter(o=>o.side===s).map(o=>orderLine(o,true)).join('')||empty('No active orders.'))).join('');
   }
   return `<div class="bm-label">Compare prices per 100 <select id="bm-compare">${options(data.goods.map(g=>[g,g]),good)}</select></div>
    <div class="bm-reg bm-head"><span>Market</span><span>Nearest connection</span><span>Supply</span><span>Demand</span><span>Best bid</span><span>Best ask</span><span>52w avg</span></div>${regionList().map(r=>{
      const [d,mode,town]=data.access[r],q=book(r,good);
      return button(`<span>${esc(r)}</span><span>${d?esc(town)+' · '+mode+' '+d+'w':'Home region'}</span><span>${num(q.supply)}</span><span>${num(q.demand)}</span><span class="bm-green">${num(q.bid)}</span><span class="bm-gold">${num(q.ask)}</span><span>${num(q.year)}</span>`,'region',r,'bm-reg '+(r===region?'on':''));
    }).join('')}<p class="bm-hint">Reach any town in a region within 12 weeks by land or 26 weeks by sea to access its board. Shipments travel directly between trading towns.</p>`;
 }

 function render(){
   const [distance,mode,town]=data.access[region];
   panel.innerHTML=`<header>${icon('trade')}<div><strong>Regional market</strong><small>House ${esc(data.name)} · ${num(data.gold)} gold</small></div>
    <div><select id="bm-region" aria-label="Market region">${options(regionList().map(r=>[r,r]),region)}</select><small>${distance?mode+' · '+distance+'w via '+esc(town):'Home region'}</small></div>
    ${button('↻','refresh')}${button('×','close')}</header>
    <div class="bm-tabs">${tabs.map((t,i)=>button(t+(i===1?' ('+data.orders.filter(o=>o.owner===data.name).length+')':''),'tab',i,tab===i?'on':'')).join('')}</div>
    <div role="status">${esc(data.message||'')}</div><div class="bm-body">${tab?list():market()}</div>`;
   total();
 }
 function close(){panel.hidden=true;dock.setAttribute('aria-pressed','false');draft=null;}
 async function load(form,similarId){
   if(busy)return;
   busy=true;
   try{
     const res=await fetch('/api/regional-market',{method:form?'POST':'GET',body:form,
       headers:{'X-Campaign':document.body.dataset.world,'X-Clock-View':document.querySelector('#clock').dataset.view,'X-Map-Action':'1'}});
     const next=await res.json();
     if(!res.ok)throw Error(next.error||'Refresh the market.');
     data=next;seenTurn=document.querySelector('#clock').dataset.turn;
     if(!data.access[region])region=data.home;
     if(!good)good=data.goods[0];
     const scroll=panel.querySelector('.bm-body')?.scrollTop||0;
     draft=null;
     if(similarId){
       const d=data.contracts.find(c=>c.id===similarId);
       tab=0;
       if(!d || !data.access[d.board])data.message='Contract or market no longer available.';
       else{
         good=d.resource;region=d.board;
         draft={action:'post',side:d.seller===data.name?'sell':'buy',amount:d.amount,price:100*d.gold/d.amount,duration:d.duration};
       }
     }
     render();
     if(similarId && draft)panel.querySelector('#bm-form').scrollIntoView({block:'nearest'});
     else if(!form)panel.querySelector('.bm-body').scrollTop=scroll;
     if(form)window.refreshRealm();
   }catch(e){
     (panel.querySelector('[role=status]')||panel).textContent=e.message;
   }finally{busy=false;}
 }
 document.addEventListener('low:realm',()=>{
   if(!panel.hidden && !busy && !draft && seenTurn!==document.querySelector('#clock').dataset.turn)load();
 });
 function openMarket(similarId){
   if(busy)return;
   if(!document.querySelector('#war-window').hidden)document.querySelector('#war-dock').click();
   panel.hidden=false;dock.setAttribute('aria-pressed','true');
   panel.innerHTML=empty('Reading regional listings…');load(null,similarId);
 }
 dock.onclick=()=>panel.hidden?openMarket():close();
 document.addEventListener('click',e=>{
   const btn=e.target.closest('[data-post-similar]');
   if(btn)openMarket(btn.dataset.postSimilar);
 });
 document.querySelector('#war-dock').addEventListener('click',close);
 document.addEventListener('keydown',e=>{
   if(panel.hidden||e.key!=='Escape'||document.querySelector('dialog[open]'))return;
   e.stopImmediatePropagation();if(draft){draft=null;render();}else close();
 },true);
 panel.addEventListener('click',e=>{
   e.stopPropagation();
   const b=e.target.closest('[data-do]');if(!b)return;
   const {do:act,k}=b.dataset;
   if(act==='close')return close();
   if(busy)return;
   if(act==='refresh')return load();
   if(act==='remove')return load(new URLSearchParams({action:act,id:k}));
   data.message='';draft=null;
   if(act==='tab')tab=Number(k);
   if(act==='region'){region=k;tab=0;}
   if(act==='good')good=k;
   if(['buy','sell'].includes(act)){tab=0;draft={action:'post',side:act,amount:100};}
   if(['edit','fill'].includes(act)){
     const row=data.orders.find(o=>o._id===k);
     good=row.resource;region=row.board;tab=0;draft={...row,action:act};
     if(act==='fill'){draft.side=row.side==='buy'?'sell':'buy';draft.town=null;}
   }
   render();
   if(tab===0 && (draft||act==='good') && innerWidth<=1180)
     panel.querySelector('.bm-split>section+section').scrollIntoView({block:'nearest'});
 });
 panel.onchange=e=>{
   if(e.target.id==='bm-region'){region=e.target.value;draft=null;if(tab!==1)tab=0;render();}
   if(e.target.id==='bm-product')good=e.target.value;
   if(e.target.id==='bm-compare'){good=e.target.value;render();}
   total();
 };
 panel.oninput=total;
 panel.onsubmit=e=>{
   e.preventDefault();e.stopPropagation();
   const f=e.target;
   const body=new URLSearchParams(new FormData(f));
   for(const [k,v] of Object.entries({action:draft.action,id:draft._id||'',side:draft.side,board:region,resource:good}))body.set(k,v);
   load(body);
 };
})();

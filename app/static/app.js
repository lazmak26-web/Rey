const $=x=>document.getElementById(x),fmt=(x,n=2)=>Number(x||0).toLocaleString(undefined,{maximumFractionDigits:n});
async function api(url,opt={}){let r=await fetch(url,{headers:{"Content-Type":"application/json"},...opt});if(!r.ok)throw Error(await r.text());return r.json()}
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function refresh(){try{
let [st,ps,pf,ss]=await Promise.all([api("/api/status"),api("/api/pairs"),api("/api/portfolio"),api("/api/settings")]);
$("connection").textContent=st.error?"Feed error":"Live feed connected";$("last").textContent=st.last_scan?new Date(st.last_scan).toLocaleString():st.error;
$("auto").textContent="Auto trade: "+(st.auto_paper?"ON":"OFF");$("balance").textContent=fmt(pf.balance_sol,4);$("count").textContent=pf.positions.length;$("pnl").textContent=(pf.realized_pnl_sol>=0?"+":"")+fmt(pf.realized_pnl_sol,5);$("pairsCount").textContent=ps.length;$("wallet").textContent=pf.wallet||"—";
$("rows").innerHTML=ps.length?ps.map(p=>`<tr><td><b>${esc(p.symbol)}</b><br><small>${esc(p.name)}</small></td><td class="stage">${esc(p.stage)}<br><small>${esc(p.migration)}</small></td><td class="score">${p.score}/100</td><td>$${fmt(p.price,10)}</td><td>$${fmt(p.liquidity)}</td><td>$${fmt(p.volume24)}</td><td>${(p.pressure*100).toFixed(1)}%</td><td>${p.age==null?"—":fmt(p.age,1)+"m"}</td><td><a target="_blank" rel="noopener" href="${esc(p.pool_url)}">Pool</a><a target="_blank" rel="noopener" href="${esc(p.explorer_url)}">Explorer</a></td></tr>`).join(""):`<tr><td colspan="9">${esc(st.error||"No pairs returned")}</td></tr>`;
$("positions").innerHTML=pf.positions.map(p=>`<div class="pos"><b>${esc(p.symbol)}</b> · ${fmt(p.invested,4)} SOL<br><small>Entry $${fmt(p.entry,10)} · score ${p.score}</small></div>`).join("")||"No open positions";
$("trades").innerHTML=pf.trades.map(t=>`<tr><td>${esc(t.symbol)}</td><td>$${fmt(t.entry,10)}</td><td>$${fmt(t.exit,10)}</td><td class="score">${t.pnl>=0?"+":""}${fmt(t.pnl,5)}</td><td>${esc(t.reason)}</td><td>${new Date(t.closed).toLocaleString()}</td></tr>`).join("")||'<tr><td colspan="6">No closed trades yet</td></tr>';
Object.entries(ss).forEach(([k,v])=>{let el=document.querySelector(`[name="${k}"]`);if(el)el.value=v});
}catch(e){$("connection").textContent="Backend unavailable"}}
async function scanNow(){await api("/api/scan",{method:"POST"});refresh()}
async function toggleAuto(){let enabled=$("auto").textContent.endsWith("OFF");await api("/api/auto-paper",{method:"POST",body:JSON.stringify({enabled})});refresh()}
$("form").addEventListener("submit",async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));Object.keys(d).forEach(k=>d[k]=Number(d[k]));await api("/api/settings",{method:"PUT",body:JSON.stringify(d)});refresh()});
refresh();setInterval(refresh,10000);
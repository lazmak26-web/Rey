const $=x=>document.getElementById(x), fmt=(x,n=2)=>Number(x||0).toLocaleString(undefined,{maximumFractionDigits:n});
async function api(url,opt={}){let r=await fetch(url,{headers:{"Content-Type":"application/json"},...opt});if(!r.ok)throw Error(await r.text());return r.json()}
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

// --- Phantom Wallet Integration ---
let phantomProvider = null;
async function checkPhantom() {
    if ("phantom" in window) {
        phantomProvider = window.phantom?.solana;
        if (phantomProvider?.isPhantom) {
            try {
                const resp = await phantomProvider.connect();
                $("connect-wallet").textContent = resp.publicKey.toString().slice(0,4) + "..." + resp.publicKey.toString().slice(-4);
                $("connect-wallet").classList.add("connected");
            } catch (err) {
                console.error("Connection rejected");
            }
        }
    } else {
        $("connect-wallet").textContent = "Install Phantom";
    }
}
$("connect-wallet").addEventListener("click", checkPhantom);

// --- Render Token Card ---
function renderCard(p, isMigrated = false) {
    const ageStr = p.age < 60 ? `${Math.floor(p.age)}m` : `${Math.floor(p.age/60)}h`;
    const progressHtml = p.progress ? `<div class="progress-bar"><div class="fill" style="width:${p.progress}%"></div></div>` : '';
    
    // Randomly generating the little colored dots for illustration (as seen in screenshot)
    const dots = `<span class="dot" style="color:#ff4a4a">● 25%</span> <span class="dot" style="color:#4a90e2">● DS</span> <span class="dot" style="color:#ff4a4a">● 21%</span>`;
    
    return `
    <div class="card">
        <img src="${esc(p.image)}" class="card-img" onerror="this.src='https://placehold.co/100x100?text=?'">
        <div class="card-info">
            <div class="card-title">
                <b>${esc(p.symbol)}</b> <span>${esc(p.name)}</span>
                <span class="mcap">V $${fmt(p.volume)} MC $${fmt(p.mcap)}</span>
            </div>
            <div class="card-meta">
                <span>${ageStr}</span> • 
                <span>👤 ${p.txs}</span> • 
                <span>🛒 ${p.txs}</span>
                ${isMigrated ? '<span class="badge">Migrated</span>' : ''}
            </div>
            <div class="card-stats">
                ${dots}
                <span class="dot" style="color:#4ae2a6">● ${p.dev_hold}%</span>
            </div>
            ${progressHtml}
        </div>
        <div class="card-action">
            <button class="buy-btn">⚡ 10 SOL</button>
        </div>
    </div>`;
}

// --- Refresh Data ---
async function refresh(){
    try {
        let [st, ps, pf, ss] = await Promise.all([api("/api/status"), api("/api/pairs"), api("/api/portfolio"), api("/api/settings")]);
        
        $("last").textContent = st.last_scan ? `Last scan: ${new Date(st.last_scan).toLocaleTimeString()}` : "Waiting...";
        $("auto").textContent = "Auto Trade: " + (st.auto_paper ? "ON" : "OFF");
        $("auto").className = st.auto_paper ? "btn-auto green" : "btn-auto";
        
        $("balance").textContent = fmt(pf.balance_sol, 3);
        $("pnl").textContent = (pf.realized_pnl_sol >= 0 ? "+" : "") + fmt(pf.realized_pnl_sol, 4);
        
        // Render Columns
        $("col-new").innerHTML = ps.new.length ? ps.new.map(p => renderCard(p)).join("") : '<div class="empty-state">Scanning...</div>';
        $("col-final").innerHTML = ps.final.length ? ps.final.map(p => renderCard(p)).join("") : '<div class="empty-state">No tokens match the current filters</div>';
        $("col-migrated").innerHTML = ps.migrated.length ? ps.migrated.map(p => renderCard(p, true)).join("") : '<div class="empty-state">Scanning...</div>';

        // Render Positions
        $("positions").innerHTML = pf.positions.map(p => `<div class="pos-row"><b>${esc(p.symbol)}</b> | ${fmt(p.invested,3)} SOL</div>`).join("") || "No open positions";

        // Fill form
        Object.entries(ss).forEach(([k,v])=>{
            let el=document.querySelector(`[name="${k}"]`); if(el) el.value=v;
        });

    } catch(e) {
        $("last").textContent = "Backend offline";
    }
}

async function scanNow(){ await api("/api/scan", {method:"POST"}); refresh(); }
async function toggleAuto(){ let enabled=!$("auto").textContent.includes("ON"); await api("/api/auto-paper",{method:"POST",body:JSON.stringify({enabled})}); refresh(); }
$("form").addEventListener("submit", async e => { 
    e.preventDefault(); 
    let d=Object.fromEntries(new FormData(e.target)); 
    Object.keys(d).forEach(k=>d[k]=Number(d[k])); 
    await api("/api/settings",{method:"PUT",body:JSON.stringify(d)}); 
    refresh(); 
});

// Init
refresh();
setInterval(refresh, 5000); // refresh faster (5s)
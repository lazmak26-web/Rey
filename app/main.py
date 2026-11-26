import asyncio, os, sqlite3, time
from datetime import datetime, timezone
from pathlib import Path
import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

DB = os.getenv("DATABASE_PATH", "crez_trench.db")
STARTING = float(os.getenv("STARTING_BALANCE_SOL", "10"))
INTERVAL = max(10, int(os.getenv("SCAN_INTERVAL", "30")))
API = "https://api.geckoterminal.com/api/v2"
HEADERS = {"Accept": "application/json;version=20230302"}

DEFAULTS = dict(position_size_sol=.25, max_positions=5, min_score=65,
    min_liquidity_usd=5000, min_volume_24h_usd=1000,
    stop_loss_pct=15, take_profit_pct=35, max_hold_minutes=60)
settings = DEFAULTS.copy()
pairs, last_scan, scan_error, auto_paper = [], None, None, False
app = FastAPI(title="CREZ TRENCH AI", version="2.0")
app.mount("/static", StaticFiles(directory="app/static"), name="static")

def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS portfolio(id INTEGER PRIMARY KEY CHECK(id=1), balance REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS positions(address TEXT PRIMARY KEY, symbol TEXT, name TEXT,
          entry REAL, quantity REAL, invested REAL, opened REAL, score INTEGER);
        CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT,
          symbol TEXT, entry REAL, exit REAL, invested REAL, proceeds REAL, pnl REAL,
          reason TEXT, closed TEXT);
        """)
        c.execute("INSERT OR IGNORE INTO portfolio VALUES(1,?)", (STARTING,))

def number(x):
    try: return float(x or 0)
    except (TypeError, ValueError): return 0.0

async def get_json(url, params=None):
    async with httpx.AsyncClient(timeout=15, headers=HEADERS) as client:
        r = await client.get(url, params=params)
        r.raise_for_status()
        return r.json()

def normalize(item):
    a = item.get("attributes", {})
    rel = item.get("relationships", {})
    address = a.get("address")
    vol = a.get("volume_usd") or {}
    tx = (a.get("transactions") or {}).get("h1") or {}
    buys, sells = int(number(tx.get("buys"))), int(number(tx.get("sells")))
    total = buys + sells
    created = a.get("pool_created_at")
    age = None
    if created:
        try:
            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
            age = max(0, (datetime.now(timezone.utc)-dt).total_seconds()/60)
        except ValueError: pass
    dex = (rel.get("dex", {}).get("data") or {}).get("id", "unknown")
    name = a.get("name") or "Unknown pool"
    return dict(address=address, name=name, symbol=name.split("/")[0].strip()[:24],
        price=number(a.get("base_token_price_usd")), liquidity=number(a.get("reserve_in_usd")),
        fdv=number(a.get("fdv_usd")), volume24=number(vol.get("h24")),
        volume1=number(vol.get("h1")), buys=buys, sells=sells,
        pressure=buys/total if total else 0, age=age, dex=dex,
        pool_url=f"https://www.geckoterminal.com/solana/pools/{address}" if address else "",
        explorer_url=f"https://solscan.io/token/{address}" if address else "")

def score(p):
    s=0
    if p["liquidity"]>=25000:s+=25
    elif p["liquidity"]>=10000:s+=18
    elif p["liquidity"]>=5000:s+=10
    if p["volume24"]>=100000:s+=20
    elif p["volume24"]>=25000:s+=15
    elif p["volume24"]>=5000:s+=10
    elif p["volume24"]>=1000:s+=5
    if p["pressure"]>=.70:s+=20
    elif p["pressure"]>=.58:s+=14
    elif p["pressure"]>=.50:s+=8
    if p["buys"]>=50:s+=15
    elif p["buys"]>=20:s+=10
    elif p["buys"]>=5:s+=5
    if p["age"] is not None:
        if p["age"]<=15:s+=15
        elif p["age"]<=180:s+=10
        elif p["age"]<=1440:s+=5
    return min(s,100)

def stage(p):
    if p["age"] is not None and p["age"]<=15:return "NEW PAIR"
    if "pump" in p["dex"].lower():return "PUMP-FUN RELATED DEX"
    if p["age"] is not None and p["age"]>180 and p["volume1"]>0:return "LATE-STAGE ACTIVITY"
    if p["dex"].lower() in ("raydium","orca","meteora"):return "DEX POOL — MIGRATION UNVERIFIED"
    return "ACTIVE PAIR"

def portfolio():
    with db() as c:
        bal=c.execute("SELECT balance FROM portfolio WHERE id=1").fetchone()["balance"]
        pos=[dict(x) for x in c.execute("SELECT * FROM positions")]
        trades=[dict(x) for x in c.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 50")]
        pnl=c.execute("SELECT COALESCE(SUM(pnl),0) AS p FROM trades").fetchone()["p"]
    return dict(balance_sol=bal, positions=pos, trades=trades, realized_pnl_sol=pnl)

def paper_buy(p):
    if not p["address"] or p["price"]<=0:return
    with db() as c:
        if c.execute("SELECT 1 FROM positions WHERE address=?",(p["address"],)).fetchone():return
        if c.execute("SELECT COUNT(*) n FROM positions").fetchone()["n"]>=settings["max_positions"]:return
        bal=c.execute("SELECT balance FROM portfolio WHERE id=1").fetchone()["balance"]
        amount=min(settings["position_size_sol"],bal)
        if amount<=0:return
        c.execute("UPDATE portfolio SET balance=balance-? WHERE id=1",(amount,))
        c.execute("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?)",
          (p["address"],p["symbol"],p["name"],p["price"],amount/p["price"],amount,time.time(),p["score"]))

async def manage():
    with db() as c: positions=[dict(x) for x in c.execute("SELECT * FROM positions")]
    for pos in positions:
        try:
            data=await get_json(f'{API}/networks/solana/pools/{pos["address"]}')
            p=normalize(data.get("data",{})); price=p["price"]
            if price<=0:continue
            change=(price/pos["entry"]-1)*100
            held=(time.time()-pos["opened"])/60
            reason="STOP LOSS" if change<=-settings["stop_loss_pct"] else (
              "TAKE PROFIT" if change>=settings["take_profit_pct"] else (
              "TIME EXIT" if held>=settings["max_hold_minutes"] else None))
            if not reason:continue
            proceeds=pos["invested"]*price/pos["entry"]; pnl=proceeds-pos["invested"]
            with db() as c:
                c.execute("UPDATE portfolio SET balance=balance+? WHERE id=1",(proceeds,))
                c.execute("INSERT INTO trades(address,symbol,entry,exit,invested,proceeds,pnl,reason,closed) VALUES(?,?,?,?,?,?,?,?,?)",
                  (pos["address"],pos["symbol"],pos["entry"],price,pos["invested"],proceeds,pnl,reason,datetime.now(timezone.utc).isoformat()))
                c.execute("DELETE FROM positions WHERE address=?",(pos["address"],))
        except Exception: pass

async def scan():
    global pairs,last_scan,scan_error
    try:
        result=await get_json(f"{API}/networks/solana/new_pools",{"page":1})
        found=[]
        for item in result.get("data",[]):
            p=normalize(item)
            if not p["address"] or p["price"]<=0:continue
            p["score"]=score(p);p["stage"]=stage(p);p["migration"]="UNVERIFIED"
            p["flags"]=[]
            if p["liquidity"]<5000:p["flags"].append("Low liquidity")
            if p["buys"]+p["sells"]==0:p["flags"].append("No 1h transaction sample")
            if p["age"] is not None and p["age"]<2:p["flags"].append("Very new pool")
            found.append(p)
        pairs=sorted(found,key=lambda x:x["score"],reverse=True)
        last_scan=datetime.now().astimezone().isoformat();scan_error=None
        if auto_paper:
            for p in pairs:
                if p["score"]>=settings["min_score"] and p["liquidity"]>=settings["min_liquidity_usd"] and p["volume24"]>=settings["min_volume_24h_usd"]:
                    paper_buy(p)
        await manage()
    except Exception as e:scan_error=str(e)

async def scanner():
    while True:
        await scan()
        await asyncio.sleep(INTERVAL)

@app.on_event("startup")
async def startup():
    init_db()
    asyncio.create_task(scanner())

@app.get("/",response_class=HTMLResponse)
async def home():return Path("app/static/index.html").read_text(encoding="utf-8")
@app.get("/api/status")
async def status():return dict(last_scan=last_scan,error=scan_error,auto_paper=auto_paper,interval=INTERVAL)
@app.get("/api/pairs")
async def get_pairs():return pairs
@app.post("/api/scan")
async def scan_route():
    await scan();return dict(count=len(pairs),last_scan=last_scan,error=scan_error)
@app.get("/api/portfolio")
async def get_portfolio():return portfolio()
@app.get("/api/settings")
async def get_settings():return settings
class Settings(BaseModel):
    position_size_sol:float=Field(gt=0,le=10)
    max_positions:int=Field(ge=1,le=20)
    min_score:int=Field(ge=0,le=100)
    min_liquidity_usd:float=Field(ge=0)
    min_volume_24h_usd:float=Field(ge=0)
    stop_loss_pct:float=Field(gt=0,le=90)
    take_profit_pct:float=Field(gt=0,le=500)
    max_hold_minutes:int=Field(ge=1,le=10080)
@app.put("/api/settings")
async def put_settings(body:Settings):
    settings.update(body.model_dump());return settings
@app.post("/api/auto-paper")
async def set_auto(body:dict):
    global auto_paper
    auto_paper=bool(body.get("enabled",False));return {"enabled":auto_paper}

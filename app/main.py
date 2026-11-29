import asyncio, os, sqlite3, time, base64
from datetime import datetime, timezone
from pathlib import Path
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv()

import base58
from solders.keypair import Keypair
from solders.transaction import VersionedTransaction
from solders import message as solders_message
from solana.rpc.async_api import AsyncClient
from solana.rpc.types import TxOpts
from solana.rpc.commitment import Processed, Confirmed

DB = os.getenv("DATABASE_PATH", "crez_trench.db")
INTERVAL = max(5, int(os.getenv("SCAN_INTERVAL", "15"))) # lowered for faster sniping
SLIPPAGE_BPS = int(os.getenv("SLIPPAGE_BPS", "300"))
RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
PRIVATE_KEY_B58 = os.getenv("SOLANA_PRIVATE_KEY", "")

API_GECKO = "https://api.geckoterminal.com/api/v2"
API_PUMP = "https://frontend-api.pump.fun/coins" # Unofficial pump.fun frontend API
JUP_QUOTE = "https://quote-api.jup.ag/v6/quote"
JUP_SWAP = "https://quote-api.jup.ag/v6/swap"
SOL_MINT = "So11111111111111111111111111111111111111112"

if not PRIVATE_KEY_B58:
    print("WARNING: SOLANA_PRIVATE_KEY not set. Trades will fail.")
    KEYPAIR = None
    PUBKEY = "Not configured"
else:
    KEYPAIR = Keypair.from_bytes(base58.b58decode(PRIVATE_KEY_B58))
    PUBKEY = str(KEYPAIR.pubkey())

_rpc = None
def rpc():
    global _rpc
    if _rpc is None:
        _rpc = AsyncClient(RPC_URL)
    return _rpc

DEFAULTS = dict(position_size_sol=.1, max_positions=5, min_score=65,
    min_liquidity_usd=3000, min_volume_24h_usd=1000,
    stop_loss_pct=15, take_profit_pct=35, max_hold_minutes=60)
settings = DEFAULTS.copy()
pairs, last_scan, scan_error, auto_paper = {"new":[], "final":[], "migrated":[]}, None, None, False
app = FastAPI(title="CREZ TRENCH AI", version="4.0")
app.mount("/static", StaticFiles(directory="app/static"), name="static")

def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS positions(address TEXT PRIMARY KEY, symbol TEXT, name TEXT,
          entry REAL, quantity REAL, invested REAL, opened REAL, score INTEGER, tx_sig TEXT);
        CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT,
          symbol TEXT, entry REAL, exit REAL, invested REAL, proceeds REAL, pnl REAL,
          reason TEXT, closed TEXT, tx_sig TEXT);
        """)

def number(x):
    try: return float(x or 0)
    except (TypeError, ValueError): return 0.0

async def get_json(url, params=None, headers=None):
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, params=params, headers=headers or {})
        r.raise_for_status()
        return r.json()

async def sol_balance():
    if not KEYPAIR: return 0.0
    resp = await rpc().get_balance(KEYPAIR.pubkey(), commitment=Confirmed)
    return resp.value / 1_000_000_000

async def portfolio():
    bal = await sol_balance()
    with db() as c:
        pos=[dict(x) for x in c.execute("SELECT * FROM positions")]
        trades=[dict(x) for x in c.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 50")]
        pnl=c.execute("SELECT COALESCE(SUM(pnl),0) AS p FROM trades").fetchone()["p"]
    return dict(balance_sol=bal, positions=pos, trades=trades, realized_pnl_sol=pnl, wallet=PUBKEY)

# --- Jupiter & Swap Logic ---
async def jup_quote(input_mint, output_mint, amount, slippage_bps):
    params = dict(inputMint=input_mint, outputMint=output_mint, amount=str(amount), slippageBps=str(slippage_bps))
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(JUP_QUOTE, params=params)
        r.raise_for_status()
        return r.json()

async def jup_swap_tx(quote, user_pubkey):
    payload = dict(quoteResponse=quote, userPublicKey=user_pubkey, wrapAndUnwrapSol=True, dynamicComputeUnitLimit=True, prioritizationFeeLamports="auto")
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(JUP_SWAP, json=payload)
        r.raise_for_status()
        return r.json()["swapTransaction"]

async def sign_and_send(swap_tx_b64):
    raw = VersionedTransaction.from_bytes(base64.b64decode(swap_tx_b64))
    sig = KEYPAIR.sign_message(solders_message.to_bytes_versioned(raw.message))
    signed = VersionedTransaction.populate(raw.message, [sig])
    resp = await rpc().send_raw_transaction(bytes(signed), opts=TxOpts(skip_preflight=False, preflight_commitment=Processed))
    return str(resp.value)

async def real_buy(p):
    if not KEYPAIR or p["price"] <= 0: return
    with db() as c:
        if c.execute("SELECT 1 FROM positions WHERE address=?", (p["address"],)).fetchone(): return
        if c.execute("SELECT COUNT(*) n FROM positions").fetchone()["n"] >= settings["max_positions"]: return
    
    bal = await sol_balance()
    amount_sol = min(settings["position_size_sol"], max(0.0, bal - 0.01))
    if amount_sol <= 0.005: return
    lamports = int(amount_sol * 1_000_000_000)
    try:
        quote = await jup_quote(SOL_MINT, p["address"], lamports, SLIPPAGE_BPS)
        tx_b64 = await jup_swap_tx(quote, PUBKEY)
        sig = await sign_and_send(tx_b64)
        with db() as c:
            c.execute("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?,?)",
                (p["address"], p["symbol"], p["name"], p["price"], 0, amount_sol, time.time(), p["score"], sig))
    except Exception as e: print("BUY FAIL", p["symbol"], e)

async def token_balance_ui(mint: str) -> int:
    try:
        if not KEYPAIR: return 0
        resp = await rpc().get_token_accounts_by_owner(KEYPAIR.pubkey(), mint=mint, commitment=Confirmed)
        return sum(int(acc.account.data.parsed["info"]["tokenAmount"]["amount"]) for acc in resp.value)
    except Exception: return 0

async def real_sell(pos, reason):
    if not KEYPAIR: return
    mint = pos["address"]
    try:
        raw_amount = await token_balance_ui(mint)
        if raw_amount <= 0: return
        quote = await jup_quote(mint, SOL_MINT, raw_amount, SLIPPAGE_BPS)
        tx_b64 = await jup_swap_tx(quote, PUBKEY)
        sig = await sign_and_send(tx_b64)
        proceeds = int(quote.get("outAmount", 0)) / 1_000_000_000
        pnl = proceeds - pos["invested"]
        with db() as c:
            c.execute("INSERT INTO trades(address,symbol,entry,exit,invested,proceeds,pnl,reason,closed,tx_sig) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (mint, pos["symbol"], pos["entry"], pos["entry"], pos["invested"], proceeds, pnl, reason, datetime.now(timezone.utc).isoformat(), sig))
            c.execute("DELETE FROM positions WHERE address=?", (mint,))
    except Exception as e: print("SELL FAIL", pos["symbol"], e)

async def manage():
    with db() as c: positions=[dict(x) for x in c.execute("SELECT * FROM positions")]
    for pos in positions:
        try:
            # Get latest price via GeckoTerminal pool
            data = await get_json(f'{API_GECKO}/networks/solana/pools/{pos["address"]}')
            price = number(data.get("data", {}).get("attributes", {}).get("base_token_price_usd"))
            if price<=0: continue
            change=(price/pos["entry"]-1)*100
            held=(time.time()-pos["opened"])/60
            reason="STOP LOSS" if change<=-settings["stop_loss_pct"] else ("TAKE PROFIT" if change>=settings["take_profit_pct"] else ("TIME EXIT" if held>=settings["max_hold_minutes"] else None))
            if reason: await real_sell(pos, reason)
        except Exception: pass

# --- Scanner Logic ---
async def scan():
    global pairs, last_scan, scan_error
    try:
        # 1. Fetch from Pump.fun API for exact metrics
        pump_data = await get_json(f"{API_PUMP}/advanced?sort=created_timestamp&order=DESC&limit=50")
        
        new_list, final_list, migrated_list = [], [], []
        
        for item in pump_data:
            # Parse Pump data
            mcap = number(item.get("usd_market_cap"))
            if mcap < 5000: continue # filter absolute trash
            
            # Format for UI
            p = {
                "address": item.get("mint"),
                "name": item.get("name"),
                "symbol": item.get("symbol"),
                "image": item.get("image_uri"),
                "mcap": mcap,
                "volume": number(item.get("volume_24h")),
                "txs": int(item.get("tx_count", 0)),
                "age": (time.time() - (item.get("created_timestamp", time.time()) / 1000)) / 60,
                "dev_hold": number(item.get("creator_holding_percentage", 0)),
                "bundled": number(item.get("bundled_percentage", 0)),
                "url": f"https://pump.fun/coin/{item.get('mint')}"
            }
            
            # Categorize based on Pump.fun's internal status
            # If it has a Raydium pool or complete bonding curve -> Migrated
            # If it's close to migrating -> Final Stretch
            # Else -> New
            if item.get("raydium_pool") or item.get("complete"):
                migrated_list.append(p)
            elif item.get("bonding_curve_progress", 0) > 80:
                p["progress"] = item.get("bonding_curve_progress")
                final_list.append(p)
            else:
                new_list.append(p)

        # Sort by newest / volume
        pairs = {
            "new": new_list[:10], # Top 10 newest
            "final": final_list[:10],
            "migrated": sorted(migrated_list, key=lambda x: x["mcap"], reverse=True)[:10]
        }
        
        last_scan = datetime.now().astimezone().isoformat()
        scan_error = None
        
        if auto_paper:
            # The bot only snipes from the "New" list
            for p in pairs["new"]:
                if p["mcap"] >= settings["min_liquidity_usd"]: # Using MCAP as liquidity proxy for pump
                    await real_buy(p)
        await manage()
        
    except Exception as e:
        scan_error = str(e)
        print("SCAN ERROR:", e)

async def scanner():
    while True:
        await scan()
        await asyncio.sleep(INTERVAL)

@app.on_event("startup")
async def startup():
    init_db()
    asyncio.create_task(scanner())

@app.get("/", response_class=HTMLResponse)
async def home(): return Path("app/static/index.html").read_text(encoding="utf-8")

@app.get("/api/status")
async def status(): return dict(last_scan=last_scan, error=scan_error, auto_paper=auto_paper, interval=INTERVAL, wallet=PUBKEY)

@app.get("/api/pairs")
async def get_pairs(): return pairs

@app.post("/api/scan")
async def scan_route():
    await scan()
    return dict(last_scan=last_scan, error=scan_error)

@app.get("/api/portfolio")
async def get_portfolio(): return await portfolio()

@app.get("/api/settings")
async def get_settings(): return settings

class Settings(BaseModel):
    position_size_sol: float = Field(gt=0, le=10)
    max_positions: int = Field(ge=1, le=20)
    min_score: int = Field(ge=0, le=100)
    min_liquidity_usd: float = Field(ge=0)
    min_volume_24h_usd: float = Field(ge=0)
    stop_loss_pct: float = Field(gt=0, le=90)
    take_profit_pct: float = Field(gt=0, le=500)
    max_hold_minutes: int = Field(ge=1, le=10080)

@app.put("/api/settings")
async def put_settings(body: Settings):
    settings.update(body.model_dump())
    return settings

@app.post("/api/auto-paper")
async def set_auto(body: dict):
    global auto_paper
    auto_paper = bool(body.get("enabled", False))
    return {"enabled": auto_paper}
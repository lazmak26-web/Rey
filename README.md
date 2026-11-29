# CREZ TRENCH AI

Local Solana market research and paper-trading dashboard.

## Install (Windows PowerShell)
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000

## Install (Linux/macOS)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Features:
- Live Solana new-pool feed from GeckoTerminal public API.
- Liquidity, volume, price, transactions, buy pressure, pool age and DEX.
- Transparent 0-100 opportunity score.
- SQLite portfolio, watchlist-ready pool identifiers and trade history.
- Automatic paper entries and exits with configurable limits.
- Browser dashboard.

This release does not connect a wallet, request seed phrases/private keys, sign transactions,
or execute real-money trades. GeckoTerminal's public feed can be delayed or rate-limited.
Pool age and DEX are not proof of Pump.fun graduation or migration. Migration is labeled
unverified unless an authoritative source confirms it.

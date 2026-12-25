# WorkFlow Voice

**Your Business. Just Speak.**

A universal, voice-first business management platform built for retail & kirana stores, dairies, pharmacies, hardware stores, wholesalers, service studios, and small-to-medium businesses.

## Highlights

- **Voice-First Persistent Assistant:** Animated live Web Audio waveform, listening/processing/speaking indicators, browser SpeechRecognition + SpeechSynthesis, conversational follow-ups, idempotent recording, undo last transaction, and confirmation gates for sensitive deletions.
- **Official Voqalize Managed Agent Adapter (No MCP):** Clean server-side adapter (`backend/voice/voqalize_adapter.py`) supporting only officially documented Voqalize endpoints and embed script. See [docs/VOQALIZE_INTEGRATION.md](docs/VOQALIZE_INTEGRATION.md).
- **Multi-Business & Adaptive Dashboards:** One account can manage multiple businesses. The Setup Wizard tailors navigation and features per category (`retail`, `dairy`, `pharmacy`, `hardware`, `wholesale`, `services`, `other`).
- **Atomic SQLite Ledger & Audit Trail:** `BEGIN IMMEDIATE` transactions update sales, inventory, customer credit balances, reorder lists, and audit logs together — voice replies never confirm a write until SQLite commits.
- **Distinctive Editorial UI:** Deep forest green, warm ivory, vivid coral, lime, and muted charcoal with `Fraunces` display typography and custom interactive SVG charts.

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Optional: configure environment variables
cp .env.example .env

# 3. Start the FastAPI server (auto-creates SQLite schema & Indian demo data)
python -m uvicorn backend.main:app --reload --port 8000
```

Open **http://127.0.0.1:8000** in your browser.

### Demo Account (Pre-Seeded)
- **Email:** `ananya@workflowvoice.in` (or phone `9876543210`)
- **Password:** `Demo@2026`
- **Businesses included:**
  1. **Shree Lakshmi Kirana** (Retail/Kirana — Pune)
  2. **Gokul Fresh Dairy** (Dairy — Anand)

### Example Voice Commands
- `"Show me today's revenue"`
- `"Ramesh paid 2,000 rupees"`
- `"How much does Ramesh owe?"`
- `"Record a sale of 5 kg Basmati Rice"`
- `"Add 20 boxes to inventory"` *(prompts for product if omitted, keeps conversational context!)*
- `"Which products are running low?"`
- `"Prepare my reorder list"`
- `"Show this month's performance"`
- `"Undo my last transaction"`

## Project Structure

```text
frontend/
  index.html
  css/          # tokens.css, base.css, auth.css, app.css, voice.css
  js/           # api.js, charts.js, voice.js, views.js, app.js
backend/
  main.py
  config/       # Environment settings
  auth/         # scrypt password hashing, session tokens, ownership isolation
  database/     # schema.sql, SQLite WAL connection, demo seed data
  models/       # Pydantic request schemas
  services/     # Business config, atomic transactions, analytics, backups
  voice/        # Voqalize Managed Agent adapter & natural-language engine
  routes/       # Auth, business, dashboard, records, voice routes
docs/
  VOQALIZE_INTEGRATION.md
  DEPLOYMENT.md
```

## Documentation
- [Voqalize Managed Agent Integration](docs/VOQALIZE_INTEGRATION.md)
- [Deployment Guide](docs/DEPLOYMENT.md)

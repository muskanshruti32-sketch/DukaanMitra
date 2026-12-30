# AI Shop Assistant

A small-shop ledger for plain-text sales, customer udhaar, payments, inventory, daily summaries, and CSV exports. FastAPI powers a simple browser interface. SQLite is the tested, self-contained demo database. A MySQL connection path using PyMySQL is included, but it has not been verified against a live MySQL server here.

## Safety model

Text extraction creates a pending draft only. The owner reviews the suggestion and explicitly approves or declines it. Approval validates shop ownership, catalog products, positive quantities, catalog prices, payment amounts, and available stock inside one database transaction. Sale-entry overpayments apply to the customer’s older dues and any remaining excess becomes customer credit. A failed approval rolls back both stock and sale changes. Sales edits and reversals create audit entries. Payment operations update sale balances in the same transaction.

## Features

- Plain text sale suggestions using a mock parser, or optional OpenAI JSON extraction. Plain text restock requests such as “add 10 stocks of tea” become owner-approved stock additions, never sales.
- Owner approval queue with warnings for unmatched products/customers, price differences, and low stock.
- Product names, aliases, units, prices, stock, and moving-average low-stock alerts.
- Customer balances, purchase history, partial payments, and payment history. Payments above the outstanding dues clear dues to zero and keep the excess as customer advance credit; dues never go negative.
- Daily and seven-day summaries, plus product and customer totals/dues.
- Owner-reviewed payment reminder drafts (no sending integration).
- Transaction edit/reversal endpoints with audit trail.
- Per-shop authentication and query scoping.
- CSV exports for sales, customers, payments, and inventory.

## Requirements

Python 3.10 or newer. SQLite is included with Python. MySQL 8+ is optional and requires a running server. No frontend build step is needed.

## Setup (PowerShell)

```powershell
cd ai-shop-assistant
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

There is no need to activate the virtual environment. Calling its Python executable directly also avoids PowerShell execution-policy blocks and ensures packages install into `.venv`. Edit `.env` if needed. The defaults use local SQLite and mock LLM mode. Start the app from this directory:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000. The database `shop.db` is created automatically on startup. On first visit, create a shop and owner account. Passwords are PBKDF2 hashed; sessions are signed and expire after 24 hours.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./shop.db` | SQLite file or `mysql://user:password@localhost:3306/ai_shop` |
| `AUTH_SECRET` | local development fallback | Set a unique, long random value before deployment |
| `LLM_MODE` | `mock` | `mock` or `openai` |
| `OPENAI_API_KEY` | empty | Secret for optional LLM extraction and reminder drafts |
| `LLM_MODEL` | `gpt-4o-mini` | OpenAI model name |
| `CORS_ORIGINS` | `http://localhost:8000` | Comma-separated browser origins |
| `LOG_LEVEL` | `INFO` | Python logging verbosity |

Never commit `.env` or live customer information. Do not expose `AUTH_SECRET` or API keys in browser code.

## Database initialization and MySQL

SQLite tables initialize automatically. To create a MySQL database, create an empty database and set `DATABASE_URL` to its connection string before starting the server. The startup routine creates tables. `schema.sql` is also included for review. Use a dedicated MySQL account with access only to this database. Back up the database before deploying or upgrading.

## Mock mode and seed data

Mock mode does not need a network connection or API key. It detects catalog product names and aliases, quantities, known customer names, and simple paid amounts. Treat its output as a suggestion and review before approving.

Optional sample shop (safe to rerun; it fills missing demo data and does not duplicate the included sample transactions):

```powershell
.\.venv\Scripts\python.exe seed/load_seed.py
```

The seed creates or completes the fictional `Demo Kirana` shop. Login: `demo` / `demo12345`. Its catalog has Rice (₹65/kg), Milk (₹30/litre), and Tea (₹120/pack), with aliases, stock, and thresholds. It adds fictional customers Asha and Ravi, three approved sales (including unpaid and partially paid balances), two payment records, and one pending Rice sale for owner review. Tea stock is intentionally low so the inventory alert is visible. These are demonstration records, not real customer details. The demo username and password are public sample credentials; never use them in a deployed environment.

## Optional OpenAI mode

Install the dependencies, then set in `.env`:

```dotenv
LLM_MODE=openai
OPENAI_API_KEY=your-secret-key
LLM_MODEL=gpt-4o-mini
```

Restart the server. The key stays on the backend. Extraction results remain pending and require explicit approval. Provider failures are logged server-side and returned as a helpful error.

## API examples

Create an owner/shop:

```powershell
$signup = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/auth/signup -ContentType 'application/json' -Body '{"shop_name":"Corner Shop","username":"owner1","password":"change-me-123"}'
$h = @{ Authorization = "Bearer $($signup.token)" }
```

Add a product, extract a pending sale, inspect it, then approve the suggestion:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/products -Headers $h -ContentType 'application/json' -Body '{"name":"Rice","aliases":["chawal"],"unit":"kg","price":60,"stock":20,"low_stock_threshold":5}'
$draft = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/sales/parse -Headers $h -ContentType 'application/json' -Body '{"text":"2 rice, paid 50"}'
$draft | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post "http://127.0.0.1:8000/api/drafts/$($draft.draft_id)/approve" -Headers $h -ContentType 'application/json' -Body ($draft.suggestion | ConvertTo-Json -Depth 5 -Compress)
```

Useful endpoints: `GET /api/products`, `GET /api/customers`, `GET /api/drafts`, `POST /api/drafts/{id}/decline`, `POST /api/drafts/{id}/approve-stock`, `GET /api/sales`, `POST /api/payments`, `PATCH /api/sales/{id}`, `POST /api/sales/{id}/reverse`, `GET /api/reports`, `POST /api/reminders/draft`, `GET /api/audit`, and `GET /api/export/{sales|customers|payments|inventory}.csv`. Swagger docs are at `/docs`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The core tests cover owner approval and decline, plain-text restock approval, stock and price validation, sale-entry overpayments applied to older customer dues, payment overages/customer credit, transaction edits/reversals, audit events, authentication, and shop separation.

## Troubleshooting

- `Address already in use`: choose another port, for example `.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8010`.
- `401 Please log in`: sign in again; the signed session lasts 24 hours.
- `Insufficient stock` or `Price mismatch`: edit the suggestion or update the product catalog before approval.
- SQLite permission errors: run the app from a writable project directory and check that `shop.db` is not locked by another process.
- MySQL connection errors: confirm the server is running, the database and account exist, and `DATABASE_URL` has the right credentials.
- OpenAI errors: check server logs, key, model, network access, and `LLM_MODE`; use `mock` for offline demonstration.

## License

MIT. See [LICENSE](LICENSE).



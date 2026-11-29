
# AlgoTrade Pro

### Asynchronous Algorithmic Trading Simulator Backend

[![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688.svg)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL-336791.svg)](https://www.postgresql.org/)
[![SQLAlchemy](https://img.shields.io/badge/ORM-SQLAlchemy-red.svg)](https://www.sqlalchemy.org/)
[![Status](https://img.shields.io/badge/Status-In%20Development-orange.svg)]()

**AlgoTrade Pro** is an educational algorithmic trading simulator backend built with Python and FastAPI. The project aims to provide a secure, asynchronous backend for simulated trading, wallet management, portfolio tracking, and real-time market price updates.

> This is an educational simulation project. It does not execute real financial trades or provide investment advice.

---

## Project Objectives

The main objectives are:

- Build a RESTful backend using FastAPI.
- Implement secure user authentication with JWT.
- Manage virtual wallets and asset balances.
- Simulate buy and sell transactions.
- Maintain an immutable transaction ledger.
- Ensure transactional integrity during trades.
- Prevent race conditions using database row locking.
- Provide portfolio summaries and transaction history.
- Stream simulated market prices using WebSockets.
- Write unit and integration tests.

## Technology Stack

| Technology | Purpose |
|---|---|
| Python | Core programming language |
| FastAPI | REST API framework |
| PostgreSQL | Relational database |
| SQLAlchemy 2.x | Database ORM |
| Pydantic v2 | Data validation and settings |
| Alembic | Database migrations |
| AsyncPG | Asynchronous PostgreSQL driver |
| python-jose | JWT authentication |
| Passlib | Password hashing |
| HTTPX | Asynchronous HTTP requests |
| Pytest | Automated testing |
| WebSockets | Real-time price streaming |

## Architecture

The project follows a modular architecture:

```text
AlgoTrade-Pro/
│
├── src/
│   ├── core/
│   │   └── config.py
│   │
│   ├── models/
│   ├── schemas/
│   ├── services/
│   ├── api/
│   ├── repositories/
│   └── websocket/
│
├── tests/
│   ├── unit/
│   └── integration/
│
├── alembic/
│
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

## Implemented Features

- [x] User registration and authentication
- [x] JWT access token management
- [x] Virtual wallet creation and balance management
- [x] Asset management and catalog
- [x] External asset price integration (HTTPX & Alpha Vantage with fallback)
- [x] Simulated buy and sell operations
- [x] Immutable transaction ledger
- [x] Atomic database transactions with rollback protection
- [x] Row-level locking for concurrent trades
- [x] Portfolio aggregation and valuation
- [x] Transaction history and holdings queries
- [x] WebSocket-based simulated price updates (`/ws/prices`)
- [x] Comprehensive unit and integration test suite

## Getting Started

### 1. Clone the repository

```bash
git clone https://github.com/Santan-kumar01/AlgoTrade-Pro.git
cd AlgoTrade-Pro
```

### 2. Create a virtual environment

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

### 3. Install dependencies

```powershell
python -m pip install -r requirements.txt
```

### 4. Configure environment variables

Create a local environment file:

```powershell
Copy-Item .env.example .env
```

Update `.env` with your local PostgreSQL credentials and a secure secret key.

Example configuration:

```env
APP_NAME=AlgoTrade Pro
APP_ENV=development
DATABASE_URL=postgresql+asyncpg://postgres:your_password@localhost:5432/algotrade_pro
SECRET_KEY=your_secure_secret_key
ACCESS_TOKEN_EXPIRE_MINUTES=30
ALPHA_VANTAGE_API_KEY=your_api_key
```

**Security:** Never commit your `.env` file or expose real API keys and secret credentials.

### 5. Database setup

Create a PostgreSQL database named:

```sql
CREATE DATABASE algotrade_pro;
```

Database migrations and connection setup will be documented as those components are implemented.

## Running the Application

The FastAPI application entry point is implemented and ready.

Start the local development server:

```powershell
uvicorn src.main:app --reload
```

Interactive documentation and streaming endpoints:

- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`
- WebSocket Live Price Stream: `ws://127.0.0.1:8000/ws/prices`

> [!NOTE]
> **OpenAPI / Swagger UI Scope:** Interactive documentation at `/docs` and `/redoc` covers REST endpoints. The WebSocket endpoint (`/ws/prices`) operates on a persistent bidirectional full-duplex protocol and does not appear in OpenAPI REST paths. See the [WebSocket Live Price Stream](#websocket-live-price-stream-wsprices) section below for complete protocol documentation.

### Key API & WebSocket Endpoints

| Category | Method | Endpoint | Description |
|---|---|---|---|
| Authentication | POST | `/api/v1/auth/register` | Register new user account |
| Authentication | POST | `/api/v1/auth/login` | Login and receive JWT access token |
| Authentication | GET | `/api/v1/auth/me` | Retrieve authenticated user profile |
| Wallet | GET | `/api/v1/wallet` | Retrieve wallet balance and status |
| Portfolio | GET | `/api/v1/portfolio` | Retrieve current portfolio holdings and value |
| Portfolio | GET | `/api/v1/portfolio/analytics` | Retrieve portfolio analytics and risk metrics |
| Trading | POST | `/api/v1/trades/buy` | Execute simulated buy order |
| Trading | POST | `/api/v1/trades/sell` | Execute simulated sell order |
| Trading | GET | `/api/v1/trades/history` | Retrieve paginated transaction ledger |
| Trading | GET | `/api/v1/trades/holdings` | Retrieve consolidated asset holdings |
| Trading | GET | `/api/v1/trades/{transaction_id}` | Retrieve specific transaction details |
| Pricing | GET | `/api/v1/prices/{symbol}` | Fetch asset price (Alpha Vantage quote with cache & fallback) |
| Pricing | GET | `/api/v1/prices` | Fetch prices for multiple assets concurrently |
| Market Stream | WS | `/ws/prices` | Simulated live market price stream (full-duplex WebSocket) |
| Health | GET | `/health` | Service health status check |

## WebSocket Live Price Stream (`/ws/prices`)

The platform includes a real-time WebSocket price streaming service hosted at:
```text
ws://127.0.0.1:8000/ws/prices
```

### 1. Connection & Handshake

Upon establishing a connection, the server accepts the socket and sends a welcome handshake containing the list of available assets and a snapshot of current market prices:

```json
{
  "type": "connected",
  "message": "Connected to AlgoTrade Pro simulated live price stream.",
  "available_symbols": ["BTC", "ETH", "SOL", "AAPL", "MSFT", "GOOGL", "AMZN", "TSLA", "NVDA"],
  "snapshot": {
    "BTC": "65000.00",
    "ETH": "3500.00",
    "SOL": "150.00",
    "AAPL": "180.00",
    "MSFT": "420.00",
    "GOOGL": "175.00",
    "AMZN": "185.00",
    "TSLA": "240.00",
    "NVDA": "120.00"
  }
}
```

### 2. Subscription State Semantics

The server maintains an active subscription state per client:
- **`None` (Default upon connection):** Client receives price ticks for **all** supported symbols.
- **Non-Empty Set (e.g. `{"BTC", "ETH"}`):** Client receives price ticks **only** for specified symbols.
- **Empty Set (`set()`):** Client is **muted** and receives zero price ticks, while the connection remains open for commands.

### 3. Client Commands & Message Protocol

All client messages must be formatted as valid JSON objects containing a `"type"` string:

#### A. Heartbeat (`ping` / `pong`)
Keep connections alive through firewalls and load balancers:
- **Client Request:** `{"type": "ping"}`
- **Server Response:**
  ```json
  {
    "type": "pong",
    "timestamp": "2026-11-29T14:10:00.000000+00:00"
  }
  ```

#### B. Selective Subscribe
Subscribe to one or more specific asset symbols:
- **Client Request:** `{"type": "subscribe", "symbols": ["BTC", "ETH"]}`
- **Server Response:**
  ```json
  {
    "type": "subscribed",
    "symbols": ["BTC", "ETH"],
    "message": "Subscribed to BTC, ETH."
  }
  ```

#### C. Subscribe to All Symbols
Subscribe to every supported market symbol using wildcard `"*"`:
- **Client Request:** `{"type": "subscribe", "symbols": ["*"]}` *(or `{"type": "subscribe"}`)*
- **Server Response:**
  ```json
  {
    "type": "subscribed",
    "symbols": ["*"],
    "message": "Subscribed to all symbols."
  }
  ```

#### D. Selective Unsubscribe
Remove specific symbols while preserving other active subscriptions:
- **Client Request:** `{"type": "unsubscribe", "symbols": ["BTC"]}`
- **Server Response:**
  ```json
  {
    "type": "unsubscribed",
    "unsubscribed_symbols": ["BTC"],
    "active_subscriptions": ["ETH"],
    "message": "Unsubscribed from BTC."
  }
  ```

#### E. Full Unsubscribe (Mute All Ticks)
Stop all price tick delivery while keeping the WebSocket connection open:
- **Client Request:** `{"type": "unsubscribe"}` *(or `{"type": "unsubscribe", "symbols": ["*"]}`)*
- **Server Response:**
  ```json
  {
    "type": "unsubscribed",
    "symbols": [],
    "message": "Unsubscribed from all price updates."
  }
  ```

#### F. On-Demand Price Snapshot (`get_prices`)
Request the current price snapshot without waiting for the next periodic tick:
- **Client Request:** `{"type": "get_prices"}`
- **Server Response:**
  ```json
  {
    "type": "snapshot",
    "data": {
      "BTC": "65123.45000000",
      "ETH": "3512.80000000",
      "SOL": "151.20000000"
    }
  }
  ```

### 4. Outgoing Price Tick Broadcasts

When market ticks occur, the server broadcasts updates matching the client's subscription filter:

```json
{
  "type": "price_update",
  "symbol": "BTC",
  "price": "65123.45000000",
  "currency": "USD",
  "change_pct": 0.19,
  "source": "simulated",
  "timestamp": "2026-11-29T14:10:00.123456+00:00"
}
```

> [!IMPORTANT]
> Every price update frame contains `"source": "simulated"` to explicitly identify ticks as simulated micro-market fluctuations.

### 5. Error Responses

Malformed JSON or invalid message payloads return structured error messages without dropping the connection:

```json
{
  "type": "error",
  "message": "Field 'symbols' must be a list of string symbols."
}
```

### 6. Testing the WebSocket Endpoint

You can interact with `/ws/prices` using any standard WebSocket client:

- **Using `wscat` (Node.js):**
  ```bash
  npm install -g wscat
  wscat -c ws://127.0.0.1:8000/ws/prices
  ```
- **Using Python (`websockets` library):**
  ```python
  import asyncio
  import websockets

  async def stream_prices():
      async with websockets.connect("ws://127.0.0.1:8000/ws/prices") as ws:
          handshake = await ws.recv()
          print("Connected:", handshake)
          while True:
              msg = await ws.recv()
              print("Tick:", msg)

  asyncio.run(stream_prices())
  ```
- **Using Browser Console:**
  ```javascript
  const socket = new WebSocket("ws://127.0.0.1:8000/ws/prices");
  socket.onmessage = (event) => console.log("Received:", JSON.parse(event.data));
  socket.send(JSON.stringify({ type: "subscribe", symbols: ["BTC"] }));
  ```

## Asset Pricing Architecture & Source Transparency

AlgoTrade Pro integrates external asset pricing with caching and resilient fallback:

### 1. External Provider (Alpha Vantage)
- The application queries the Alpha Vantage `GLOBAL_QUOTE` API using an asynchronous HTTPX client.
- When an API key is configured via `ALPHA_VANTAGE_API_KEY`, live market quotes are requested.

### 2. In-Memory Cache (TTL)
- Market quotes are cached in-memory with a default TTL of 60 seconds (`DEFAULT_CACHE_TTL_SECONDS = 60`).
- This minimizes external latency and prevents exhausting provider rate limits.
- Responses served from memory are flagged with `source="cache"`.

### 3. Resilient Fallback
- **Missing / Placeholder API Key:** When `ALPHA_VANTAGE_API_KEY` is not set or retains its placeholder value (`your_api_key_here`), external calls are bypassed and deterministic reference prices are served.
- **Provider Rate Limiting:** When the external provider returns rate-limit advisories (`"Note"` or `"Information"`), the service gracefully serves stale cache or falls back to reference prices.
- **Network Timeouts:** A 5.0-second timeout prevents external network hang-ups from blocking trade flows.

### 4. Source Transparency Matrix

Every price returned by the API or WebSocket stream explicitly identifies its origin:

| `source` Value | Channel | Meaning |
|---|---|---|
| `alpha_vantage` | REST API | Real-time quote fetched directly from the Alpha Vantage API |
| `cache` | REST API | Quote served from in-memory cache within TTL |
| `fallback` | REST API | Deterministic reference price (used when external API is unconfigured, rate-limited, or timed out) |
| `simulated` | WebSocket | Micro-market fluctuation generated by the simulated price feed |

> [!CAUTION]
> Fallback prices and WebSocket ticks are educational simulations. They must never be represented or relied upon as verified real-world financial market prices.

## Testing

The project uses Pytest for automated testing.

Run the test suite:

```powershell
pytest
```

Run tests with coverage:

```powershell
pytest --cov=src --cov-report=term-missing
```

Test coverage will expand as application modules are developed.

## Development Roadmap

| Phase | Focus |
|---|---|
| Phase 1 | Project setup and configuration |
| Phase 2 | Database models and authentication |
| Phase 3 | Wallet, assets and price services |
| Phase 4 | Trading engine and transaction integrity |
| Phase 5 | Concurrency and portfolio management |
| Phase 6 | WebSockets and automated testing |
| Phase 7 | Documentation and final validation |

## Engineering Priorities

This project prioritizes:

- Secure configuration and authentication
- Asynchronous application design
- Accurate financial calculations using Decimal
- Atomic transaction processing
- Safe concurrent database operations
- Maintainable modular architecture
- Meaningful automated tests
- Clear technical documentation

## Project Information

- **Project:** AlgoTrade Pro
- **Category:** Fintech / Backend Development
- **Language:** Python
- **Framework:** FastAPI
- **Development Period:** 9 November 2026 – 9 December 2026
- **Repository:** [GitHub - AlgoTrade-Pro](https://github.com/Santan-kumar01/AlgoTrade-Pro)

## Disclaimer

AlgoTrade Pro is developed strictly for educational and software engineering purposes. All balances and trades are simulated. This project is not connected to a real brokerage account and must not be used as a source of financial or investment advice.

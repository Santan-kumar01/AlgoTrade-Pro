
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
| Pricing | GET | `/api/v1/prices/{symbol}` | Fetch real-time market price for asset |
| Pricing | GET | `/api/v1/prices` | Fetch prices for multiple assets concurrently |
| Market Stream | WS | `/ws/prices` | Stream real-time simulated market price updates |
| Health | GET | `/health` | Service health status check |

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

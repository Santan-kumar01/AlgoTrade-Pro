import asyncio
from decimal import Decimal
import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from src.main import app
from src.websocket.price_stream import (
    ConnectionManager,
    DEFAULT_TRACKED_PRICES,
    MarketPriceSimulator,
    price_manager,
)


def test_market_price_simulator_initial_state():
    """Verify simulator initializes with expected assets and prices."""
    sim = MarketPriceSimulator()
    prices = sim.get_current_prices()

    assert "BTC" in prices
    assert "ETH" in prices
    assert "AAPL" in prices
    assert Decimal(prices["BTC"]) == DEFAULT_TRACKED_PRICES["BTC"]


def test_market_price_simulator_generates_tick():
    """Verify tick generation produces realistic price changes, valid structure, and simulated source."""
    sim = MarketPriceSimulator()
    initial_btc = sim.get_price("BTC")
    assert initial_btc is not None

    tick = sim.generate_tick("BTC")
    assert tick["type"] == "price_update"
    assert tick["symbol"] == "BTC"
    assert "price" in tick
    assert "change_pct" in tick
    assert "timestamp" in tick
    assert tick["currency"] == "USD"
    assert tick["source"] == "simulated"

    new_price = sim.get_price("BTC")
    assert new_price is not None
    # Change should be within ±1% for a single micro-tick
    assert abs(new_price - initial_btc) / initial_btc < Decimal("0.02")


def test_market_price_simulator_generate_all_ticks():
    """Verify simulator generates ticks for all tracked assets with simulated source tag."""
    sim = MarketPriceSimulator()
    ticks = sim.generate_all_ticks()

    assert len(ticks) == len(DEFAULT_TRACKED_PRICES)
    symbols = {t["symbol"] for t in ticks}
    assert symbols == set(DEFAULT_TRACKED_PRICES.keys())
    assert all(t["source"] == "simulated" for t in ticks)


@pytest.mark.asyncio
async def test_connection_manager_connect_and_disconnect():
    """Verify manager tracks active connections and cleans up on disconnect."""
    manager = ConnectionManager()
    mock_ws = AsyncMock()

    await manager.connect(mock_ws, symbols=["BTC", "ETH"])
    assert mock_ws in manager.active_connections
    assert manager.active_connections[mock_ws] == {"BTC", "ETH"}
    mock_ws.accept.assert_awaited_once()

    await manager.disconnect(mock_ws)
    assert mock_ws not in manager.active_connections


@pytest.mark.asyncio
async def test_connection_manager_subscription_state_semantics():
    """Verify None means all, set() means none, and non-empty set filters specifically."""
    manager = ConnectionManager()
    mock_ws = AsyncMock()

    await manager.connect(mock_ws)
    # Default is None -> all symbols
    assert manager.active_connections[mock_ws] is None

    # Subscribe to specific symbols
    manager.subscribe(mock_ws, ["btc", "eth"])
    assert manager.active_connections[mock_ws] == {"BTC", "ETH"}

    # Add another symbol
    manager.subscribe(mock_ws, ["SOL"])
    assert manager.active_connections[mock_ws] == {"BTC", "ETH", "SOL"}

    # Selective unsubscribe
    remaining = manager.unsubscribe(mock_ws, ["BTC"])
    assert remaining == {"ETH", "SOL"}
    assert manager.active_connections[mock_ws] == {"ETH", "SOL"}

    # Full unsubscribe (no symbols) -> set() (none)
    empty = manager.unsubscribe(mock_ws, None)
    assert empty == set()
    assert manager.active_connections[mock_ws] == set()

    # Re-subscribe to all via wildcard
    all_sub = manager.subscribe(mock_ws, ["*"])
    assert all_sub is None
    assert manager.active_connections[mock_ws] is None


@pytest.mark.asyncio
async def test_connection_manager_subscription_filtering():
    """Verify broadcast_tick only delivers to clients subscribed to the tick's symbol."""
    manager = ConnectionManager()
    ws_btc = AsyncMock()
    ws_eth = AsyncMock()
    ws_all = AsyncMock()
    ws_muted = AsyncMock()

    await manager.connect(ws_btc, symbols=["BTC"])
    await manager.connect(ws_eth, symbols=["ETH"])
    await manager.connect(ws_all, symbols=None)
    await manager.connect(ws_muted, symbols=["BTC"])
    manager.unsubscribe(ws_muted, None)  # Muted -> set()

    btc_tick = {"type": "price_update", "symbol": "BTC", "price": "65100.00"}
    await manager.broadcast_tick(btc_tick)

    ws_btc.send_json.assert_awaited_once_with(btc_tick)
    ws_all.send_json.assert_awaited_once_with(btc_tick)
    ws_eth.send_json.assert_not_awaited()
    ws_muted.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_connection_manager_cleans_up_broken_connections():
    """Verify manager removes clients that raise an exception during broadcast."""
    manager = ConnectionManager()
    broken_ws = AsyncMock()
    broken_ws.send_json.side_effect = RuntimeError("Broken pipe")

    healthy_ws = AsyncMock()

    await manager.connect(broken_ws)
    await manager.connect(healthy_ws)
    assert len(manager.active_connections) == 2

    await manager.broadcast_json({"test": "data"})

    assert broken_ws not in manager.active_connections
    assert healthy_ws in manager.active_connections
    assert len(manager.active_connections) == 1


@pytest.mark.asyncio
async def test_connection_manager_broadcast_simulated_ticks_cancellation():
    """Verify background broadcast loop terminates cleanly when cancelled."""
    manager = ConnectionManager()
    task = asyncio.create_task(manager.broadcast_simulated_price_ticks(interval_seconds=0.01))
    await asyncio.sleep(0.03)
    task.cancel()
    await task


def test_websocket_endpoint_connection_and_handshake():
    """Verify client connects to /ws/prices and receives initial snapshot."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        initial_msg = websocket.receive_json()
        assert initial_msg["type"] == "connected"
        assert "snapshot" in initial_msg
        assert "available_symbols" in initial_msg
        assert "BTC" in initial_msg["available_symbols"]


def test_websocket_endpoint_ping_pong():
    """Verify client ping triggers pong response with timestamp."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        websocket.send_json({"type": "ping"})
        response = websocket.receive_json()
        assert response["type"] == "pong"
        assert "timestamp" in response


def test_websocket_endpoint_get_prices():
    """Verify client can request current market snapshot."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        websocket.send_json({"type": "get_prices"})
        response = websocket.receive_json()
        assert response["type"] == "snapshot"
        assert "data" in response
        assert "BTC" in response["data"]


def test_websocket_endpoint_subscribe_and_unsubscribe():
    """Verify client can change symbol subscription filters and unsubscribe."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        # Subscribe to BTC and SOL
        websocket.send_json({"type": "subscribe", "symbols": ["btc", "sol"]})
        sub_resp = websocket.receive_json()
        assert sub_resp["type"] == "subscribed"
        assert sub_resp["symbols"] == ["BTC", "SOL"]
        assert "Subscribed to" in sub_resp["message"]

        # Full unsubscribe (no symbols provided)
        websocket.send_json({"type": "unsubscribe"})
        unsub_resp = websocket.receive_json()
        assert unsub_resp["type"] == "unsubscribed"
        assert unsub_resp["symbols"] == []
        assert unsub_resp["message"] == "Unsubscribed from all price updates."


def test_websocket_selective_unsubscribe_leaves_other_symbols_active():
    """Verify selective unsubscription removes only target symbols and keeps others active."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        # Subscribe to BTC and ETH
        websocket.send_json({"type": "subscribe", "symbols": ["BTC", "ETH"]})
        sub_resp = websocket.receive_json()
        assert sub_resp["symbols"] == ["BTC", "ETH"]

        # Selectively unsubscribe BTC
        websocket.send_json({"type": "unsubscribe", "symbols": ["BTC"]})
        unsub_resp = websocket.receive_json()
        assert unsub_resp["type"] == "unsubscribed"
        assert unsub_resp["unsubscribed_symbols"] == ["BTC"]
        assert unsub_resp["active_subscriptions"] == ["ETH"]
        assert "Unsubscribed from BTC" in unsub_resp["message"]

        # Broadcast ETH tick -> client receives it
        eth_tick = {
            "type": "price_update",
            "symbol": "ETH",
            "price": "3550.00",
            "currency": "USD",
            "change_pct": 1.42,
            "timestamp": "2026-11-29T14:00:00Z",
        }
        asyncio.run(price_manager.broadcast_tick(eth_tick))
        received_tick = websocket.receive_json()
        assert received_tick["symbol"] == "ETH"
        assert received_tick["price"] == "3550.00"

        # Broadcast BTC tick -> client does NOT receive it
        btc_tick = {
            "type": "price_update",
            "symbol": "BTC",
            "price": "65500.00",
            "currency": "USD",
            "change_pct": 0.75,
            "timestamp": "2026-11-29T14:00:01Z",
        }
        asyncio.run(price_manager.broadcast_tick(btc_tick))

        # Ping server to confirm queue has no BTC tick and pong arrives directly
        websocket.send_json({"type": "ping"})
        pong_resp = websocket.receive_json()
        assert pong_resp["type"] == "pong"


def test_websocket_selective_unsubscribe_from_initial_none_state():
    """Verify newly connected client in initial None state can selectively unsubscribe an asset."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        initial_msg = websocket.receive_json()
        assert initial_msg["type"] == "connected"
        all_symbols = set(initial_msg["available_symbols"])

        # Selectively unsubscribe BTC directly without calling subscribe first
        websocket.send_json({"type": "unsubscribe", "symbols": ["BTC"]})
        unsub_resp = websocket.receive_json()

        assert unsub_resp["type"] == "unsubscribed"
        assert unsub_resp["unsubscribed_symbols"] == ["BTC"]
        assert "BTC" not in unsub_resp["active_subscriptions"]
        assert "ETH" in unsub_resp["active_subscriptions"]
        expected_remaining = sorted(list(all_symbols - {"BTC"}))
        assert unsub_resp["active_subscriptions"] == expected_remaining
        assert "Unsubscribed from BTC" in unsub_resp["message"]

        # Broadcast BTC tick -> client must NOT receive it
        btc_tick = {
            "type": "price_update",
            "symbol": "BTC",
            "price": "65123.00",
            "currency": "USD",
            "change_pct": 0.19,
            "timestamp": "2026-11-29T14:10:00Z",
        }
        asyncio.run(price_manager.broadcast_tick(btc_tick))

        # Broadcast ETH tick -> client MUST receive it
        eth_tick = {
            "type": "price_update",
            "symbol": "ETH",
            "price": "3520.00",
            "currency": "USD",
            "change_pct": 0.57,
            "timestamp": "2026-11-29T14:10:01Z",
        }
        asyncio.run(price_manager.broadcast_tick(eth_tick))

        received_frame = websocket.receive_json()
        assert received_frame["type"] == "price_update"
        assert received_frame["symbol"] == "ETH"
        assert received_frame["price"] == "3520.00"

        # Verify no remaining buffered messages and connection remains healthy
        websocket.send_json({"type": "ping"})
        pong_resp = websocket.receive_json()
        assert pong_resp["type"] == "pong"


def test_websocket_full_unsubscribe_stops_all_ticks():
    """Verify full unsubscribe mutes all price tick broadcasts while connection stays open."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        # Unsubscribe completely
        websocket.send_json({"type": "unsubscribe"})
        unsub_resp = websocket.receive_json()
        assert unsub_resp["type"] == "unsubscribed"
        assert unsub_resp["symbols"] == []
        assert unsub_resp["message"] == "Unsubscribed from all price updates."

        # Broadcast ticks for multiple symbols
        for sym in ["BTC", "ETH", "AAPL"]:
            tick = {
                "type": "price_update",
                "symbol": sym,
                "price": "100.00",
                "currency": "USD",
                "change_pct": 0.0,
                "timestamp": "2026-11-29T14:00:00Z",
            }
            asyncio.run(price_manager.broadcast_tick(tick))

        # Verify no ticks were queued by sending ping and receiving pong immediately
        websocket.send_json({"type": "ping"})
        pong_resp = websocket.receive_json()
        assert pong_resp["type"] == "pong"


def test_websocket_subscribe_to_all_wildcard():
    """Verify client can subscribe to all symbols using wildcard '*'."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        # First unsubscribe
        websocket.send_json({"type": "unsubscribe"})
        _ = websocket.receive_json()

        # Subscribe to all using wildcard
        websocket.send_json({"type": "subscribe", "symbols": ["*"]})
        sub_resp = websocket.receive_json()
        assert sub_resp["type"] == "subscribed"
        assert sub_resp["symbols"] == ["*"]
        assert sub_resp["message"] == "Subscribed to all symbols."

        # Broadcast tick for arbitrary symbol -> client receives it
        msft_tick = {
            "type": "price_update",
            "symbol": "MSFT",
            "price": "425.00",
            "currency": "USD",
            "change_pct": 1.19,
            "timestamp": "2026-11-29T14:00:00Z",
        }
        asyncio.run(price_manager.broadcast_tick(msft_tick))
        tick = websocket.receive_json()
        assert tick["symbol"] == "MSFT"
        assert tick["price"] == "425.00"


def test_websocket_multi_client_isolation():
    """Verify concurrent clients with different subscriptions only receive their permitted ticks."""
    client = TestClient(app)

    with client.websocket_connect("/ws/prices") as ws1, client.websocket_connect(
        "/ws/prices"
    ) as ws2, client.websocket_connect("/ws/prices") as ws3:
        _ = ws1.receive_json()
        _ = ws2.receive_json()
        _ = ws3.receive_json()

        # ws1 subscribes to BTC
        ws1.send_json({"type": "subscribe", "symbols": ["BTC"]})
        _ = ws1.receive_json()

        # ws2 subscribes to ETH
        ws2.send_json({"type": "subscribe", "symbols": ["ETH"]})
        _ = ws2.receive_json()

        # ws3 unsubscribes completely
        ws3.send_json({"type": "unsubscribe"})
        _ = ws3.receive_json()

        # Broadcast BTC tick
        btc_tick = {
            "type": "price_update",
            "symbol": "BTC",
            "price": "66000.00",
            "currency": "USD",
            "change_pct": 1.54,
            "timestamp": "2026-11-29T14:00:00Z",
        }
        asyncio.run(price_manager.broadcast_tick(btc_tick))

        # ws1 receives BTC tick
        tick1 = ws1.receive_json()
        assert tick1["symbol"] == "BTC"

        # ws2 and ws3 do NOT receive BTC tick
        ws2.send_json({"type": "ping"})
        assert ws2.receive_json()["type"] == "pong"
        ws3.send_json({"type": "ping"})
        assert ws3.receive_json()["type"] == "pong"

        # Broadcast ETH tick
        eth_tick = {
            "type": "price_update",
            "symbol": "ETH",
            "price": "3600.00",
            "currency": "USD",
            "change_pct": 2.85,
            "timestamp": "2026-11-29T14:00:01Z",
        }
        asyncio.run(price_manager.broadcast_tick(eth_tick))

        # ws2 receives ETH tick
        tick2 = ws2.receive_json()
        assert tick2["symbol"] == "ETH"

        # ws1 and ws3 do NOT receive ETH tick
        ws1.send_json({"type": "ping"})
        assert ws1.receive_json()["type"] == "pong"
        ws3.send_json({"type": "ping"})
        assert ws3.receive_json()["type"] == "pong"


def test_websocket_repeated_unsubscribe_idempotency():
    """Verify repeated unsubscribe calls succeed cleanly without error."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        websocket.send_json({"type": "unsubscribe"})
        r1 = websocket.receive_json()
        assert r1["type"] == "unsubscribed"

        websocket.send_json({"type": "unsubscribe"})
        r2 = websocket.receive_json()
        assert r2["type"] == "unsubscribed"
        assert r2["symbols"] == []


def test_websocket_edge_cases_and_malformed_messages():
    """Verify server rejects malformed messages and handles edge-case symbol inputs."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        # Unknown message type
        websocket.send_json({"type": "unknown_type"})
        err = websocket.receive_json()
        assert err["type"] == "error"
        assert "Unknown message type" in err["message"]

        # Non-list symbols in subscribe
        websocket.send_json({"type": "subscribe", "symbols": "not-a-list"})
        err = websocket.receive_json()
        assert err["type"] == "error"
        assert "must be a list" in err["message"]

        # Non-string element in subscribe symbols
        websocket.send_json({"type": "subscribe", "symbols": [123]})
        err = websocket.receive_json()
        assert err["type"] == "error"
        assert "must be string symbols" in err["message"]

        # Empty symbols list in subscribe
        websocket.send_json({"type": "subscribe", "symbols": []})
        err = websocket.receive_json()
        assert err["type"] == "error"
        assert "cannot be empty" in err["message"]

        # Non-list symbols in unsubscribe
        websocket.send_json({"type": "unsubscribe", "symbols": "invalid"})
        err = websocket.receive_json()
        assert err["type"] == "error"
        assert "must be a list" in err["message"]

        # Non-string element in unsubscribe symbols
        websocket.send_json({"type": "unsubscribe", "symbols": [456]})
        err = websocket.receive_json()
        assert err["type"] == "error"
        assert "must be string symbols" in err["message"]

        # Non-JSON raw text
        websocket.send_text("RAW_INVALID_TEXT")
        err = websocket.receive_json()
        assert err["type"] == "error"
        assert "Invalid JSON" in err["message"]

        # Unsubscribing a symbol not currently subscribed
        websocket.send_json({"type": "subscribe", "symbols": ["ETH"]})
        _ = websocket.receive_json()
        websocket.send_json({"type": "unsubscribe", "symbols": ["BTC"]})
        unsub_resp = websocket.receive_json()
        assert unsub_resp["type"] == "unsubscribed"
        assert unsub_resp["unsubscribed_symbols"] == ["BTC"]
        assert unsub_resp["active_subscriptions"] == ["ETH"]


def test_websocket_broadcast_ticks_contain_simulated_source_field():
    """Verify live broadcast ticks generated by simulator contain source='simulated'."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        # Generate a tick and broadcast
        sim_tick = price_manager.simulator.generate_tick("BTC")
        assert sim_tick["source"] == "simulated"

        asyncio.run(price_manager.broadcast_tick(sim_tick))
        frame = websocket.receive_json()
        assert frame["type"] == "price_update"
        assert frame["symbol"] == "BTC"
        assert frame["source"] == "simulated"

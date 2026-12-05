"""Which public bridges can move one exact token between two chains.

LI.FI quotes live routes. A chain pair is not enough: the token contract has to
be on that route. When nothing matches, the caller must not invent a bridge.
"""

from __future__ import annotations

import logging
import time

import aiohttp

log = logging.getLogger(__name__)

_ROUTES_URL = "https://li.quest/v1/advanced/routes"
_TOKEN_URL = "https://li.quest/v1/token"
_TIMEOUT = aiohttp.ClientTimeout(total=8)
_CACHE_SEC = 600

# LI.FI chain id. Chains absent here cannot be checked, so no bridge is named.
_CHAIN_IDS = {
    "ethereum": 1,
    "arbitrum": 42161,
    "base": 8453,
    "bsc": 56,
    "optimism": 10,
    "polygon": 137,
    "avalanche": 43114,
    "gnosis": 100,
    "unichain": 130,
    "sei": 1329,
    "sonic": 146,
    "soneium": 1868,
    "ronin": 2020,
    "cronos": 25,
    "abstract": 2741,
    "morph": 2818,
    "zksync": 324,
    "apechain": 33139,
    "mode": 34443,
    "celo": 42220,
    "worldchain": 480,
    "mantle": 5000,
    "scroll": 534352,
    "ink": 57073,
    "linea": 59144,
    "berachain": 80094,
    "kaia": 8217,
    "metis": 1088,
}

_NAMES = {
    "across": "Across",
    "mayan": "Mayan",
    "stargate": "Stargate",
    "stargatev2": "Stargate",
    "hop": "Hop",
    "hyphen": "Hyphen",
    "cbridge": "cBridge",
    "celerim": "cBridge",
    "debridge": "deBridge",
    "debridgedln": "deBridge",
    "symbiosis": "Symbiosis",
    "relay": "Relay",
    "relaydepository": "Relay",
    "allbridge": "Allbridge",
    "wormhole": "Wormhole",
    "squid": "Squid",
    "glacis": "Glacis",
    "lifiintents": "LI.FI",
    "arbitrum": "Arbitrum Bridge",
    "optimism": "Optimism Bridge",
    "polygon": "Polygon Bridge",
    "omni": "Omni",
    "chainflip": "Chainflip",
    "thorchain": "THORChain",
    "thorswap": "THORChain",
}

_URLS = {
    "across": "https://app.across.to",
    "mayan": "https://mayan.finance",
    "stargate": "https://stargate.finance/bridge",
    "stargatev2": "https://stargate.finance/bridge",
    "hop": "https://app.hop.exchange",
    "cbridge": "https://cbridge.celer.network",
    "celerim": "https://cbridge.celer.network",
    "debridge": "https://app.debridge.finance",
    "debridgedln": "https://app.debridge.finance",
    "symbiosis": "https://app.symbiosis.finance",
    "relay": "https://relay.link/bridge",
    "relaydepository": "https://relay.link/bridge",
    "allbridge": "https://core.allbridge.io",
    "wormhole": "https://portalbridge.com",
    "squid": "https://app.squidrouter.com",
    "lifiintents": "https://jumper.exchange",
    "chainflip": "https://chainflip.io",
    "thorchain": "https://app.thorswap.finance",
    "thorswap": "https://app.thorswap.finance",
    "arbitrum": "https://bridge.arbitrum.io",
    "optimism": "https://app.optimism.io/bridge",
    "polygon": "https://portal.polygon.technology/bridge",
}

_SKIP = {"feecollection", "wrapper"}
_cache: dict[tuple[str, str, str, str], tuple[float, tuple[tuple[str, str], ...]]] = {}


def bridge_amount(price_usd: float, decimals: int) -> str:
    """About $200 of the token, clamped so a tiny price cannot overflow the quote."""
    places = decimals if 0 <= decimals <= 30 else 18
    tokens = 200 / price_usd if price_usd and price_usd > 0 else 1
    tokens = min(max(tokens, 0.01), 1_000_000)
    return str(max(int(tokens * (10**places)), 1))


def decimals_from_token(payload: object) -> int | None:
    if not isinstance(payload, dict):
        return None
    raw = payload.get("decimals")
    try:
        places = int(raw)
    except (TypeError, ValueError):
        return None
    if places < 0 or places > 30:
        return None
    return places


def bridges_from_routes(payload: object) -> tuple[tuple[str, str], ...]:
    """Cross-chain tools in a LI.FI routes payload. Fees and wrappers are not bridges."""
    if not isinstance(payload, dict):
        return ()
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    routes = payload.get("routes")
    if not isinstance(routes, list):
        return ()
    for route in routes:
        if not isinstance(route, dict):
            continue
        for step in _cross_steps(route.get("steps")):
            key = str(step.get("tool") or "").strip().lower()
            if not key or key in _SKIP or key in seen:
                continue
            details = step.get("toolDetails") if isinstance(step.get("toolDetails"), dict) else {}
            name = _NAMES.get(key) or str(details.get("name") or "").strip()
            if not name:
                continue
            label = name.casefold()
            if label in seen:
                continue
            seen.add(key)
            seen.add(label)
            url = _URLS.get(key, "")
            found.append((name, url))
            if len(found) == 3:
                return tuple(found)
    return tuple(found)


def _cross_steps(steps: object) -> list[dict]:
    found: list[dict] = []
    if not isinstance(steps, list):
        return found
    pending = list(steps)
    while pending:
        step = pending.pop(0)
        if not isinstance(step, dict):
            continue
        included = step.get("includedSteps")
        if isinstance(included, list):
            pending.extend(included)
        if step.get("type") == "cross":
            found.append(step)
    return found


async def find_bridges(
    session: aiohttp.ClientSession | None,
    buy_chain: str,
    buy_token: str,
    sell_chain: str,
    sell_token: str,
    price_usd: float,
) -> tuple[tuple[str, str], ...]:
    """Bridges that can move this contract. Empty when none do, or the check fails."""
    if session is None or not buy_token or not sell_token or buy_chain == sell_chain:
        return ()
    if _CHAIN_IDS.get(buy_chain) is None or _CHAIN_IDS.get(sell_chain) is None:
        log.info("Không kiểm tra được cầu %s → %s", buy_chain, sell_chain)
        return ()
    key = (buy_chain, buy_token.lower(), sell_chain, sell_token.lower())
    cached = _cache.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _CACHE_SEC:
        return cached[1]
    places = await _decimals(session, _CHAIN_IDS[buy_chain], buy_token)
    amount = bridge_amount(price_usd, places if places is not None else 18)
    payload = {
        "fromChainId": _CHAIN_IDS[buy_chain],
        "toChainId": _CHAIN_IDS[sell_chain],
        "fromTokenAddress": buy_token,
        "toTokenAddress": sell_token,
        "fromAmount": amount,
    }
    try:
        async with session.post(_ROUTES_URL, json=payload, timeout=_TIMEOUT) as response:
            if response.status != 200:
                log.info("Cầu %s → %s không có lộ (HTTP %s)", buy_chain, sell_chain, response.status)
                routes: tuple[tuple[str, str], ...] = ()
            else:
                body = await response.json(content_type=None)
                routes = bridges_from_routes(body)
    except (aiohttp.ClientError, TimeoutError):
        log.info("Không hỏi được cầu %s → %s, không gắn tên cầu", buy_chain, sell_chain)
        routes = ()
    _cache[key] = (now, routes)
    return routes


async def _decimals(session: aiohttp.ClientSession, chain_id: int, token: str) -> int | None:
    try:
        async with session.get(
            _TOKEN_URL,
            params={"chain": str(chain_id), "token": token},
            timeout=_TIMEOUT,
        ) as response:
            if response.status != 200:
                return None
            payload = await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError):
        return None
    return decimals_from_token(payload)

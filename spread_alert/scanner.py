"""Full scan loop: refresh CEX prices, batch DEX quotes, emit spreads."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

import aiohttp

from spread_alert.bridges import find_bridges
from spread_alert.cex import known_exchanges, kucoin_level1, load_coins, load_prices
from spread_alert.config import Config
from spread_alert.dex import DexClient
from spread_alert.logic import (
    EXCHANGE_NAMES,
    Opportunity,
    best_opportunity,
    cex_spreads,
    dex_spreads,
    coin_identity,
    normalize_address,
    raw_spread_pct,
    repriced,
    symbols_match,
)
from spread_alert.tax import lookup_tax, tax_line
from spread_alert.universe import assemble_markets

log = logging.getLogger(__name__)

SANITY_SYMBOLS = ("BTC", "ETH", "SOL")
SANITY_CHAIN = {"BTC": "ethereum", "ETH": "ethereum", "SOL": "solana"}


@dataclass(slots=True)
class ScanResult:
    markets: int
    pools: int
    dex_requests: int
    duration_sec: float
    alerts: list[Opportunity] = field(default_factory=list)
    hidden: int = 0
    leaders: list[Opportunity] = field(default_factory=list)
    sanity: list[str] = field(default_factory=list)
    chains: dict[str, int] = field(default_factory=dict)


class Scanner:
    def __init__(self, config: Config, session: aiohttp.ClientSession, seen_path: Path | None = None) -> None:
        self.config = config
        self.session = session
        self.dex = DexClient(
            session,
            per_sec=config.dex_requests_per_sec,
            batch_size=config.dex_batch_size,
            min_liquidity=config.min_dex_liquidity_usd,
        )
        self.markets = {}
        self.price_index = {}
        self.universe_at = 0.0
        self.known_pools: set[tuple[str, str]] = set()
        self.seen_path = seen_path or Path.cwd() / ".alerted-coins.txt"
        self.seen_edges = self._load_seen()
        self.watch: dict[tuple, tuple[float, float, float]] = {}
        remembered = sum(1 for key in self.seen_edges if ":" not in key)
        if remembered:
            log.info(
                "Đã nhớ %s coin. Chỉ báo lại khi lệch tăng thêm %.0f%%.",
                remembered,
                self.config.spread_threshold_pct,
            )

    async def scan(self, on_alert=None) -> ScanResult:
        started = time.monotonic()
        requests_before = self.dex.requests
        refreshed = await self._ensure_universe()
        if not self.markets:
            return ScanResult(
                markets=0,
                pools=0,
                dex_requests=self.dex.requests - requests_before,
                duration_sec=time.monotonic() - started,
            )

        alerts: list[Opportunity] = []
        leaders: list[Opportunity] = []
        hidden = 0
        repeated = 0
        lock = asyncio.Lock()
        pending: asyncio.Queue[Opportunity | None] = asyncio.Queue()

        async def sender() -> None:
            nonlocal hidden, repeated
            while True:
                item = await pending.get()
                if item is None:
                    return
                try:
                    checked = await self._kucoin_still_open(item)
                    if checked is None:
                        continue
                    item = checked
                    if item.direction == "dex_dex" and item.chain != item.sell_chain:
                        routes = await find_bridges(
                            self.session,
                            item.chain,
                            item.address,
                            item.sell_chain,
                            item.sell_address,
                            item.cex_price,
                        )
                        if not routes:
                            log.info(
                                "Bỏ %s vì không có cầu nào chuyển được %s sang %s",
                                item.base,
                                item.chain,
                                item.sell_chain,
                            )
                            continue
                        item = replace(item, bridges=routes)
                    async with lock:
                        if item.edge_pct < self.config.spread_threshold_pct:
                            continue
                        if not self._due(item):
                            repeated += 1
                            continue
                        extra_room = len(alerts) < self.config.max_alerts_per_scan
                        bigger = alerts and item.edge_pct > min(existing.edge_pct for existing in alerts)
                        if not extra_room and (not bigger or len(alerts) >= self.config.max_alerts_per_scan + 5):
                            hidden += 1
                            continue
                        self._mark(item)
                        alerts.append(item)
                    if self.session is not None:
                        found = await lookup_tax(self.session, item.chain, item.address)
                        changes: dict = {}
                        if found is not None:
                            changes.update(buy_tax=found.buy, sell_tax=found.sell, transfer_tax=found.transfer)
                        if item.direction == "dex_dex" and item.sell_address:
                            sold = await lookup_tax(self.session, item.sell_chain, item.sell_address)
                            if sold is not None:
                                changes.update(
                                    sell_buy_tax=sold.buy,
                                    sell_sell_tax=sold.sell,
                                    sell_transfer_tax=sold.transfer,
                                )
                        if changes:
                            item = replace(item, **changes)
                            async with lock:
                                if alerts:
                                    alerts[-1] = item
                            shown = tax_line(item.buy_tax, item.sell_tax, item.transfer_tax)
                            if shown:
                                log.info("%s %s", item.base, shown)
                    if on_alert is not None:
                        await on_alert(item)
                except Exception:
                    log.exception("Bỏ tin %s vì lỗi, vòng quét vẫn chạy", item.base)

        async def _consider(opportunity: Opportunity) -> None:
            nonlocal repeated
            leaders.append(opportunity)
            if opportunity.edge_pct < self.config.spread_threshold_pct:
                self.watch.pop(self._watch_key(opportunity), None)
                return
            async with lock:
                if not self._due(opportunity):
                    repeated += 1
                    return
                if not self._price_confirmed(opportunity):
                    return
            pending.put_nowait(opportunity)

        async def on_chunk(chunk: dict) -> None:
            for (chain, address), pool in chunk.items():
                try:
                    market = self.markets.get((chain, address))
                    if market is None:
                        continue
                    opportunity = best_opportunity(
                        market.listings,
                        pool,
                        token_address=address,
                        chain=chain,
                        min_volume=self.config.min_cex_quote_volume_usd,
                        min_top_notional=self.config.min_top_notional_usd,
                        max_spread=self.config.max_spread_pct,
                    )
                    if opportunity is not None:
                        await _consider(opportunity)
                except Exception:
                    log.exception("Bỏ %s trên %s vì lỗi tính lệch", address, chain)

        async def _emit_dex() -> None:
            spreads = dex_spreads(
                self.markets,
                pools,
                max_spread=self.config.max_spread_pct,
            )
            for opportunity in spreads:
                await _consider(opportunity)

        async def _emit_cex() -> None:
            spreads = cex_spreads(
                self.markets,
                min_volume=self.config.min_cex_quote_volume_usd,
                min_top_notional=self.config.min_top_notional_usd,
                max_spread=self.config.max_spread_pct,
            )
            for opportunity in spreads:
                await _consider(opportunity)

        sender_task = asyncio.create_task(sender())
        refresh = asyncio.create_task(self._refresh_loop())
        pools: dict = {}
        try:
            groups: dict[str, dict[str, list]] = defaultdict(dict)
            for (chain, address), market in self.markets.items():
                groups[chain][address] = market.listings
            groups, full_scan = select_scan_groups(groups, set() if refreshed else self.known_pools)
            if full_scan:
                log.info("Quét đủ mọi hợp đồng DEX")
            else:
                live = sum(len(item) for item in groups.values())
                log.info("Quét nhanh %s pool đã có. Vòng đủ chạy lại khi tải lại hợp đồng.", live)
            pools = await self.dex.fetch_pools(groups, on_chunk=on_chunk)
            if pools:
                if full_scan:
                    self.known_pools = set(pools)
                else:
                    self.known_pools.update(pools)
        except Exception:
            log.exception("Quét DEX lỗi")
        finally:
            refresh.cancel()
            try:
                await refresh
            except asyncio.CancelledError:
                pass
            try:
                await _emit_cex()
            except Exception:
                log.exception("Quét chênh lệch giữa các sàn CEX lỗi")
            try:
                await _emit_dex()
            except Exception:
                log.exception("Quét chênh lệch giữa các pool DEX lỗi")
            pending.put_nowait(None)
            try:
                await sender_task
            except Exception:
                log.exception("Hàng gửi tin bị lỗi, vòng này vẫn kết thúc")

        leaders.sort(key=lambda item: item.edge_pct, reverse=True)
        alerts.sort(key=lambda item: item.edge_pct, reverse=True)
        if repeated:
            log.info("Bỏ %s coin đã báo ở vòng trước", repeated)
        chain_counts = Counter(chain for chain, _address in self.markets)
        return ScanResult(
            markets=len(self.markets),
            pools=len(pools),
            dex_requests=self.dex.requests - requests_before,
            duration_sec=time.monotonic() - started,
            alerts=alerts,
            hidden=hidden,
            leaders=leaders[:15],
            sanity=sanity_lines(self.markets, pools),
            chains=dict(chain_counts),
        )

    async def _ensure_universe(self) -> bool:
        if self.markets and time.monotonic() - self.universe_at < self.config.universe_refresh_sec:
            return False
        enabled = [name for name in self.config.exchanges if name in set(known_exchanges())]
        unknown = [name for name in self.config.exchanges if name not in set(known_exchanges())]
        for name in unknown:
            log.warning("Sàn không hỗ trợ: %s", name)
        log.info("Đang tải hợp đồng và giá từ %s", ", ".join(enabled) or "(không có sàn)")
        loaded = await asyncio.gather(*(self._load_exchange(name) for name in enabled))
        coins = [coin for batch in loaded for coin in batch]
        markets, index, unmapped = assemble_markets(coins, self.config.chains)
        self.markets = markets
        self.price_index = index
        self.universe_at = time.monotonic()
        chain_counts = Counter(chain for chain, _address in markets)
        summary = ", ".join(f"{name} {count}" for name, count in chain_counts.most_common(8))
        log.info("Vũ trụ: %s hợp đồng trên %s chain (%s)", len(markets), len(chain_counts), summary or "trống")
        if unmapped:
            skipped = ", ".join(f"{name}:{count}" for name, count in unmapped.most_common(6))
            log.info("Bỏ qua chain chưa có trên DexScreener: %s", skipped)
        return True

    async def _load_exchange(self, exchange: str) -> list:
        try:
            coins = await load_coins(self.session, exchange, self.config.quotes)
        except Exception as exc:
            log.warning("Bỏ qua %s: %s", EXCHANGE_NAMES.get(exchange, exchange), exc)
            return []
        priced = sum(1 for coin in coins if coin.quote is not None)
        log.info("%s: %s coin, %s có giá %s", EXCHANGE_NAMES.get(exchange, exchange), len(coins), priced, "/".join(self.config.quotes))
        return coins

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(self.config.price_refresh_sec)
            try:
                await self._refresh_prices()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Làm mới giá CEX lỗi: %s", exc)

    async def _refresh_prices(self) -> None:
        exchanges = sorted({exchange for exchange, _base in self.price_index})

        async def one(exchange: str):
            try:
                return exchange, await load_prices(self.session, exchange, self.config.quotes)
            except Exception as exc:
                log.warning("Giá %s: %s", exchange, exc)
                return exchange, None

        results = await asyncio.gather(*(one(exchange) for exchange in exchanges))
        for exchange, prices in results:
            if not prices:
                continue
            for base, quote in prices.items():
                for listing in self.price_index.get((exchange, base), ()):
                    listing.last = quote.last
                    listing.bid = quote.bid
                    listing.ask = quote.ask
                    listing.quote_volume = quote.quote_volume
                    listing.top_notional = quote.top_notional
                    listing.bid_notional = quote.bid_notional
                    listing.ask_notional = quote.ask_notional
                    listing.low = quote.low
                    listing.high = quote.high

    def _watch_key(self, opportunity: Opportunity) -> tuple:
        return (
            opportunity.exchange,
            opportunity.sell_exchange,
            opportunity.base,
            opportunity.chain,
            opportunity.address,
            opportunity.direction,
            opportunity.sell_chain,
            opportunity.sell_address,
        )

    async def _kucoin_still_open(self, opportunity: Opportunity) -> Opportunity | None:
        """Return the alert with KuCoin's fresh last trade, or None to skip it.

        allTickers sometimes prints a tiny ask that the page never traded.
        """
        if opportunity.direction in {"cex_cex", "dex_dex"} or opportunity.exchange != "kucoin":
            return opportunity
        if self.session is None:
            return None
        symbol = opportunity.pair.replace("/", "-")
        try:
            fresh = await kucoin_level1(self.session, symbol)
        except Exception as exc:
            log.warning("KuCoin %s: không đối lại được giá, bỏ tin (%s)", opportunity.base, exc)
            return None
        if fresh is None:
            return None
        matched, divisor = symbols_match(opportunity.base, opportunity.dex_symbol)
        if not matched or divisor <= 0:
            return None
        last = fresh.last / divisor
        bid = fresh.bid / divisor if fresh.bid and fresh.bid > 0 else None
        ask = fresh.ask / divisor if fresh.ask and fresh.ask > 0 else None
        priced = repriced(
            opportunity.direction,
            last,
            bid,
            ask,
            opportunity.dex_price,
            bid_notional=fresh.bid_notional,
            ask_notional=fresh.ask_notional,
            min_notional=self.config.min_top_notional_usd,
        )
        if priced is None or priced[0] < self.config.spread_threshold_pct:
            return None
        edge, price = priced
        return replace(opportunity, edge_pct=edge, cex_price=price)

    def _price_confirmed(self, opportunity: Opportunity) -> bool:
        """Send only after a later price refresh still shows the same spread.

        One ticker poll can print a book price the exchange page never traded.
        """
        key = self._watch_key(opportunity)
        now = time.monotonic()
        previous = self.watch.get(key)
        sample = (opportunity.edge_pct, opportunity.cex_price, now, opportunity.dex_price)
        if previous is None:
            self.watch[key] = sample
            return False
        prev_edge, prev_px, seen_at = previous[0], previous[1], previous[2]
        if now - seen_at < self.config.price_refresh_sec:
            return False
        moved = prev_edge < self.config.spread_threshold_pct or prev_px <= 0
        moved = moved or abs(opportunity.cex_price - prev_px) / prev_px > 0.03
        if opportunity.direction == "dex_dex" and len(previous) >= 4:
            prev_sell = previous[3]
            if prev_sell <= 0 or abs(opportunity.dex_price - prev_sell) / prev_sell > 0.03:
                moved = True
        self.watch[key] = sample
        return not moved

    def _coin_keys(self, opportunity: Opportunity) -> set[str]:
        keys = set()
        for symbol in (opportunity.base, opportunity.dex_symbol):
            name = coin_identity(symbol)
            if name:
                keys.add(name)
        if opportunity.address:
            keys.add(f"{opportunity.chain}:{normalize_address(opportunity.address)}")
        if opportunity.sell_address:
            keys.add(f"{opportunity.sell_chain}:{normalize_address(opportunity.sell_address)}")
        return keys

    def _due(self, opportunity: Opportunity) -> bool:
        """Alert again only after the spread grows by another full threshold.

        BNB at 5% stays quiet on the next scan. It is sent again at 10%.
        """
        keys = self._coin_keys(opportunity)
        if not keys:
            return True
        known = [self.seen_edges[key] for key in keys if key in self.seen_edges]
        if not known:
            return True
        return opportunity.edge_pct + 1e-6 >= max(known) + self.config.spread_threshold_pct

    def _mark(self, opportunity: Opportunity) -> None:
        edge = opportunity.edge_pct
        for key in self._coin_keys(opportunity):
            current = self.seen_edges.get(key)
            if current is None or edge > current:
                self.seen_edges[key] = edge
        self._save_seen()

    def _save_seen(self) -> None:
        try:
            self.seen_path.parent.mkdir(parents=True, exist_ok=True)
            lines = [f"{key} {edge:.4f}" for key, edge in sorted(self.seen_edges.items())]
            self.seen_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        except OSError as exc:
            log.warning("Không lưu được danh sách coin đã báo: %s", exc)

    def _load_seen(self) -> dict[str, float]:
        if not self.seen_path.is_file():
            return {}
        try:
            text = self.seen_path.read_text(encoding="utf-8")
        except OSError as exc:
            log.warning("Không đọc được danh sách coin đã báo: %s", exc)
            return {}
        found: dict[str, float] = {}
        for line in text.splitlines():
            parts = line.split()
            if not parts:
                continue
            key = parts[0]
            if len(parts) >= 2:
                try:
                    edge = float(parts[1])
                except ValueError:
                    edge = self.config.spread_threshold_pct
            else:
                # Older files stored only the name. Treat that as an alert at the threshold.
                edge = self.config.spread_threshold_pct
            found[key] = max(found.get(key, edge), edge)
        return found


def select_scan_groups(
    groups: dict[str, dict[str, list]],
    known: set[tuple[str, str]],
) -> tuple[dict[str, dict[str, list]], bool]:
    """Return the groups to fetch, and whether this pass asks every contract.

    After a full pass, later passes only ask contracts that already had a pool.
    DexScreener allows about five requests a second, so skipping empty contracts
    is what shortens the scan. A full pass still runs when the contract list reloads.
    """
    if not known:
        return groups, True
    picked: dict[str, dict[str, list]] = {}
    for chain, by_address in groups.items():
        keep = {address: listings for address, listings in by_address.items() if (chain, address) in known}
        if keep:
            picked[chain] = keep
    if not picked:
        return groups, True
    return picked, False


def sanity_lines(markets: dict, pools: dict) -> list[str]:
    lines = []
    for symbol in SANITY_SYMBOLS:
        best = None
        preferred_chain = SANITY_CHAIN[symbol]
        for (chain, _address), market in markets.items():
            pool = pools.get((chain, _address))
            if pool is None:
                continue
            listing = next((item for item in market.listings if item.base == symbol), None)
            if listing is None:
                continue
            spread = raw_spread_pct(listing, pool)
            if spread is None:
                continue
            score = (chain == preferred_chain, pool.liquidity_usd)
            if best is None or score > best[0]:
                best = (score, listing, pool, spread, chain)
        if best is None:
            continue
        _score, listing, pool, spread, chain = best
        venue = EXCHANGE_NAMES.get(listing.exchange, listing.exchange)
        lines.append(
            f"Đối chiếu {symbol} {venue}/{chain}: CEX ${listing.last:,.4f} "
            f"DEX ${pool.price_usd:,.4f} lệch {spread:+.2f}% (thanh khoản ${pool.liquidity_usd:,.0f})"
        )
    return lines

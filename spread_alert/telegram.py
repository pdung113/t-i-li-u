"""Telegram alert formatting and delivery."""

from __future__ import annotations

import html
import logging

import aiohttp

from spread_alert.logic import (
    EXCHANGE_NAMES,
    Opportunity,
    _status_line,
    chain_label,
    dex_route_lines,
    transfer_lines,
)
from spread_alert.tax import tax_line

log = logging.getLogger(__name__)


def format_price(price: float) -> str:
    if price <= 0:
        return "$0"
    if price >= 1000:
        return f"${price:,.2f}"
    if price >= 1:
        text = f"{price:,.4f}".rstrip("0").rstrip(".")
        return f"${text}"
    text = f"{price:.12f}".rstrip("0").rstrip(".")
    if text in {"", "0"}:
        return f"${price:.6g}"
    return f"${text}"


def format_amount(amount: float) -> str:
    if amount >= 1_000_000_000:
        return f"{amount / 1_000_000_000:.2f}B"
    if amount >= 1_000_000:
        return f"{amount / 1_000_000:.2f}M"
    if amount >= 1_000:
        return f"{amount / 1_000:.1f}K"
    if amount >= 1:
        return f"{amount:.2f}".rstrip("0").rstrip(".")
    text = f"{amount:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def format_usd(amount: float) -> str:
    if amount >= 1_000_000_000:
        return f"${amount / 1_000_000_000:.2f}B"
    if amount >= 1_000_000:
        return f"${amount / 1_000_000:.2f}M"
    if amount >= 1_000:
        return f"${amount / 1_000:.1f}K"
    return f"${amount:.0f}"


def contract_lines(chain: str, address: str) -> list[str]:
    """Full contract on its own line so a tap in Telegram copies only the address."""
    if not address:
        return []
    label = f"Hợp đồng {chain_label(chain)}" if chain else "Hợp đồng"
    return [f"{html.escape(label)}:", f"<code>{html.escape(address)}</code>"]


def trade_url(exchange: str, base: str, pair: str) -> str | None:
    quote = pair.split("/")[-1]
    links = {
        "binance": f"https://www.binance.com/en/trade/{base}_{quote}",
        "gate": f"https://www.gate.io/trade/{base}_{quote}",
        "kucoin": f"https://www.kucoin.com/trade/{base}-{quote}",
        "bitget": f"https://www.bitget.com/spot/{base}{quote}",
        "htx": f"https://www.htx.com/trade/{base.lower()}_{quote.lower()}",
        "mexc": f"https://www.mexc.com/exchange/{base}_{quote}",
        "okx": f"https://www.okx.com/trade-spot/{base.lower()}-{quote.lower()}",
        "bybit": f"https://www.bybit.com/trade/spot/{base}/{quote}",
    }
    return links.get(exchange)


def _paint_notes(notes: list[str]) -> list[str]:
    """Telegram colors a diff block: lines starting with + are green, - are red."""
    painted: list[str] = []
    chunk: list[str] = []

    def flush() -> None:
        if not chunk:
            return
        body = "\n".join(chunk)
        painted.append(f'<pre><code class="language-diff">{body}</code></pre>')
        chunk.clear()

    for note in notes:
        safe = html.escape(note)
        if note in {"CEX cho rút cùng chain", "CEX cho nạp cùng chain"}:
            chunk.append(f"+ {safe}")
        elif note.startswith("Cùng chain") or note.startswith("Cầu chuyển được"):
            chunk.append(f"+ {safe}")
        elif note.startswith("Chain:") and "Cùng mạng" in note:
            chunk.append(f"+ {safe}")
        elif note.startswith("Chain DEX:") and "Cùng chain" in note:
            chunk.append(f"+ {safe}")
        elif note.startswith("Chain DEX:") and "Khác chain" in note:
            chunk.append(f"- {safe}")
        elif note.startswith(("Rút ", "Nạp ")) and "đang mở" in note:
            chunk.append(f"+ {safe}")
        elif note.startswith(("Rút ", "Nạp ")) and "đang khóa" in note:
            chunk.append(f"- {safe}")
        elif note.startswith(("Không nạp được", "Không rút được")):
            chunk.append(f"- {safe}")
        else:
            flush()
            painted.append(safe)
    flush()
    return painted


def _dex_name(dex: str) -> str:
    return dex.replace("_", " ").title()


def format_opportunity(opp: Opportunity) -> str:
    if opp.direction == "cex_cex":
        return _format_cex_pair(opp)
    if opp.direction == "dex_dex":
        return _format_dex_pair(opp)
    venue = EXCHANGE_NAMES.get(opp.exchange, opp.exchange)
    dex = opp.dex.replace("_", " ").title()
    pool = chain_label(opp.chain)
    if opp.direction == "buy_cex":
        route = f"Mua {venue} → bán {dex} ({pool})"
        note = "CEX đang rẻ hơn"
    else:
        route = f"Mua {dex} ({pool}) → bán {venue}"
        note = "DEX đang rẻ hơn"
    lines = [
        f"<b>⚡ {html.escape(opp.base)}</b>  {opp.edge_pct:.2f}%",
        html.escape(route),
        html.escape(note),
        "",
        f"CEX: <b>{format_price(opp.cex_price)}</b>",
        f"DEX: <b>{format_price(opp.dex_price)}</b> ({html.escape(opp.dex_symbol)}/{html.escape(opp.quote_symbol)})",
        f"Liquidity DEX: {format_usd(opp.liquidity_usd)}",
    ]
    if opp.liquidity_base is not None or opp.liquidity_quote is not None:
        parts = []
        if opp.liquidity_base is not None:
            parts.append(f"{format_amount(opp.liquidity_base)} {html.escape(opp.dex_symbol)}")
        if opp.liquidity_quote is not None:
            parts.append(f"{format_amount(opp.liquidity_quote)} {html.escape(opp.quote_symbol)}")
        lines.append("Trong pool: " + " · ".join(parts))
    if opp.dex_volume_h24:
        lines.append(f"Vol DEX 24h: {format_usd(opp.dex_volume_h24)}")
    shown_tax = tax_line(opp.buy_tax, opp.sell_tax, opp.transfer_tax)
    if shown_tax:
        lines.append(html.escape(shown_tax))
    if opp.quote_volume:
        lines.append(f"Vol CEX 24h: {format_usd(opp.quote_volume)}")
    lines.extend(_paint_notes(transfer_lines(opp.exchange, opp.base, opp.direction, opp.chain, opp.gates)))
    lines.extend(contract_lines(opp.chain, opp.address))
    links = []
    if opp.url:
        links.append(f'<a href="{html.escape(opp.url, quote=True)}">DexScreener</a>')
    venue_url = trade_url(opp.exchange, opp.base, opp.pair)
    if venue_url:
        links.append(f'<a href="{html.escape(venue_url, quote=True)}">{html.escape(venue)}</a>')
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def _format_dex_pair(opp: Opportunity) -> str:
    buy_chain = chain_label(opp.chain)
    sell_chain = chain_label(opp.sell_chain)
    buy_dex = _dex_name(opp.dex)
    sell_dex = _dex_name(opp.sell_exchange or opp.dex)
    sell_symbol = opp.sell_base_symbol or opp.dex_symbol
    sell_quote = opp.sell_quote_symbol or opp.quote_symbol
    lines = [
        f"<b>⚡ {html.escape(opp.base)}</b>  {opp.edge_pct:.2f}%",
        html.escape(f"Mua {buy_dex} ({buy_chain}) → bán {sell_dex} ({sell_chain})"),
        html.escape(f"Hai pool DEX, {buy_chain} đang rẻ hơn {sell_chain}"),
        "",
        f"Mua {html.escape(buy_chain)}: <b>{format_price(opp.cex_price)}</b> ({html.escape(opp.dex_symbol)}/{html.escape(opp.quote_symbol)})",
        f"Bán {html.escape(sell_chain)}: <b>{format_price(opp.dex_price)}</b> ({html.escape(sell_symbol)}/{html.escape(sell_quote)})",
        f"Liquidity {html.escape(buy_chain)}: {format_usd(opp.liquidity_usd)}",
    ]
    if opp.liquidity_base is not None or opp.liquidity_quote is not None:
        parts = []
        if opp.liquidity_base is not None:
            parts.append(f"{format_amount(opp.liquidity_base)} {html.escape(opp.dex_symbol)}")
        if opp.liquidity_quote is not None:
            parts.append(f"{format_amount(opp.liquidity_quote)} {html.escape(opp.quote_symbol)}")
        lines.append(f"Trong pool {html.escape(buy_chain)}: " + " · ".join(parts))
    if opp.dex_volume_h24:
        lines.append(f"Vol {html.escape(buy_chain)} 24h: {format_usd(opp.dex_volume_h24)}")
    if opp.sell_liquidity:
        lines.append(f"Liquidity {html.escape(sell_chain)}: {format_usd(opp.sell_liquidity)}")
    if opp.sell_liquidity_base is not None or opp.sell_liquidity_quote is not None:
        parts = []
        if opp.sell_liquidity_base is not None:
            parts.append(f"{format_amount(opp.sell_liquidity_base)} {html.escape(sell_symbol)}")
        if opp.sell_liquidity_quote is not None:
            parts.append(f"{format_amount(opp.sell_liquidity_quote)} {html.escape(sell_quote)}")
        lines.append(f"Trong pool {html.escape(sell_chain)}: " + " · ".join(parts))
    if opp.sell_volume:
        lines.append(f"Vol {html.escape(sell_chain)} 24h: {format_usd(opp.sell_volume)}")
    buy_tax = tax_line(opp.buy_tax, opp.sell_tax, opp.transfer_tax)
    if buy_tax:
        lines.append(html.escape(f"Tax {buy_chain}: {buy_tax.removeprefix('Tax DEX: ')}"))
    sell_tax = tax_line(opp.sell_buy_tax, opp.sell_sell_tax, opp.sell_transfer_tax)
    if sell_tax:
        lines.append(html.escape(f"Tax {sell_chain}: {sell_tax.removeprefix('Tax DEX: ')}"))
    lines.extend(_paint_notes(dex_route_lines(opp.chain, opp.sell_chain, opp.bridges)))
    lines.extend(contract_lines(opp.chain, opp.address))
    lines.extend(contract_lines(opp.sell_chain, opp.sell_address))
    links = []
    if opp.url:
        links.append(f'<a href="{html.escape(opp.url, quote=True)}">DexScreener {html.escape(buy_chain)}</a>')
    if opp.sell_url:
        links.append(f'<a href="{html.escape(opp.sell_url, quote=True)}">DexScreener {html.escape(sell_chain)}</a>')
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def _format_cex_pair(opp: Opportunity) -> str:
    buy = EXCHANGE_NAMES.get(opp.exchange, opp.exchange)
    sell = EXCHANGE_NAMES.get(opp.sell_exchange, opp.sell_exchange)
    pool = chain_label(opp.chain)
    lines = [
        f"<b>⚡ {html.escape(opp.base)}</b>  {opp.edge_pct:.2f}%",
        html.escape(f"Mua {buy} → bán {sell} ({pool})"),
        "Hai sàn CEX, cùng một mạng",
        "",
        f"Mua {html.escape(buy)}: <b>{format_price(opp.cex_price)}</b>",
        f"Bán {html.escape(sell)}: <b>{format_price(opp.dex_price)}</b>",
    ]
    if opp.quote_volume:
        lines.append(f"Vol {html.escape(buy)} 24h: {format_usd(opp.quote_volume)}")
    if opp.sell_volume:
        lines.append(f"Vol {html.escape(sell)} 24h: {format_usd(opp.sell_volume)}")
    shown_tax = tax_line(opp.buy_tax, opp.sell_tax, opp.transfer_tax)
    if shown_tax:
        lines.append(html.escape(shown_tax))
    notes = [f"Chain: {pool}. Cùng mạng, rút được và nạp được."]
    buy_gates = [gate for gate in opp.gates if gate.chain == opp.chain]
    sell_gates = [gate for gate in opp.sell_gates if gate.chain == opp.chain]
    notes.extend(_status_line("Rút", buy, buy_gates, opp.chain, withdraw=True))
    notes.extend(_status_line("Nạp", sell, sell_gates, opp.chain, withdraw=False))
    lines.extend(_paint_notes(notes))
    lines.extend(contract_lines(opp.chain, opp.address))
    links = []
    buy_url = trade_url(opp.exchange, opp.base, opp.pair)
    sell_pair = f"{opp.dex_symbol}/{opp.quote_symbol}" if opp.quote_symbol else opp.pair
    sell_url = trade_url(opp.sell_exchange, opp.dex_symbol, sell_pair)
    if buy_url:
        links.append(f'<a href="{html.escape(buy_url, quote=True)}">{html.escape(buy)}</a>')
    if sell_url:
        links.append(f'<a href="{html.escape(sell_url, quote=True)}">{html.escape(sell)}</a>')
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def format_startup(threshold: float, exchanges: tuple[str, ...]) -> str:
    names = ", ".join(EXCHANGE_NAMES.get(item, item) for item in exchanges)
    return (
        "<b>Đã bật theo dõi chênh lệch DEX / CEX</b>\n"
        f"Ngưỡng báo: {threshold:.2f}%\n"
        f"Sàn: {html.escape(names)}\n"
        "Mỗi vòng quét toàn bộ coin khớp hợp đồng, so cả giá cùng một coin giữa các chain DEX."
    )


def format_hidden(count: int, threshold: float) -> str:
    return f"Còn {count} cơ hội khác ≥ {threshold:.2f}% trong vòng quét này."


async def send_message(session: aiohttp.ClientSession, token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    async with session.post(url, json=payload) as response:
        body = await response.json(content_type=None)
        if response.status != 200 or not body.get("ok"):
            description = body.get("description") if isinstance(body, dict) else body
            raise RuntimeError(f"Telegram {response.status}: {description}")


async def send_alerts(
    session: aiohttp.ClientSession,
    token: str,
    chat_id: str,
    opportunities: list[Opportunity],
    hidden: int,
    threshold: float,
) -> None:
    for opportunity in opportunities:
        text = format_opportunity(opportunity)
        try:
            await send_message(session, token, chat_id, text)
        except Exception as exc:
            log.error("Không gửi được Telegram: %s", exc)
            log.info("Nội dung cảnh báo:\n%s", text)
    if hidden > 0:
        try:
            await send_message(session, token, chat_id, format_hidden(hidden, threshold))
        except Exception as exc:
            log.error("Không gửi được Telegram: %s", exc)

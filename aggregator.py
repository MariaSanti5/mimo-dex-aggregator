#!/usr/bin/env python3
"""
MiMo DEX Aggregator - DEX price comparison tool.
Queries multiple DEXs for best swap rates and finds optimal routing.
"""

import json
import logging
import time
import random
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field, asdict

from dex_clients import UniswapClient, SushiSwapClient, CurveClient, OneInchClient
from router import SwapRouter, Route, SwapQuote

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


@dataclass
class TokenInfo:
    """Token information."""
    symbol: str
    address: str
    decimals: int = 18
    chain: str = "ethereum"
    price_usd: float = 0.0
    logo_url: Optional[str] = None


@dataclass
class DEXQuote:
    """Quote from a single DEX."""
    dex: str
    input_token: str
    output_token: str
    input_amount: float
    output_amount: float
    price: float
    price_impact: float
    gas_estimate: float
    gas_cost_usd: float
    route: List[str]
    slippage: float = 0.005
    timestamp: datetime = field(default_factory=datetime.utcnow)

    @property
    def effective_price(self) -> float:
        """Price after accounting for gas costs."""
        if self.output_amount > 0:
            return (self.output_amount - self.gas_cost_usd / max(self.price, 0.0001)) / self.input_amount
        return 0.0

    @property
    def net_output(self) -> float:
        """Output amount after gas costs."""
        return self.output_amount - self.gas_cost_usd

    def to_dict(self) -> Dict[str, Any]:
        return {
            'dex': self.dex,
            'input_token': self.input_token,
            'output_token': self.output_token,
            'input_amount': self.input_amount,
            'output_amount': self.output_amount,
            'price': self.price,
            'price_impact': self.price_impact,
            'gas_estimate': self.gas_estimate,
            'gas_cost_usd': self.gas_cost_usd,
            'route': self.route,
            'effective_price': self.effective_price,
            'net_output': self.net_output,
        }


@dataclass
class AggregatedResult:
    """Aggregated quotes from multiple DEXs."""
    input_token: str
    output_token: str
    input_amount: float
    quotes: List[DEXQuote]
    best_quote: Optional[DEXQuote] = None
    timestamp: datetime = field(default_factory=datetime.utcnow)

    @property
    def best_dex(self) -> Optional[str]:
        return self.best_quote.dex if self.best_quote else None

    @property
    def savings(self) -> float:
        """Savings from best vs worst quote."""
        if len(self.quotes) < 2:
            return 0.0
        outputs = [q.net_output for q in self.quotes if q.net_output > 0]
        if len(outputs) >= 2:
            return max(outputs) - min(outputs)
        return 0.0

    @property
    def savings_pct(self) -> float:
        """Savings as percentage."""
        if len(self.quotes) < 2:
            return 0.0
        outputs = [q.net_output for q in self.quotes if q.net_output > 0]
        if len(outputs) >= 2 and min(outputs) > 0:
            return ((max(outputs) - min(outputs)) / min(outputs)) * 100
        return 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            'input_token': self.input_token,
            'output_token': self.output_token,
            'input_amount': self.input_amount,
            'best_dex': self.best_dex,
            'best_output': self.best_quote.net_output if self.best_quote else 0,
            'savings': self.savings,
            'savings_pct': self.savings_pct,
            'quotes': [q.to_dict() for q in self.quotes],
            'timestamp': self.timestamp.isoformat(),
        }


class DEXAggregator:
    """Main DEX aggregator that queries multiple DEXs for best rates."""

    POPULAR_TOKENS = {
        'ETH': TokenInfo('ETH', '0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2', 18, 'ethereum', 3200.0),
        'WETH': TokenInfo('WETH', '0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2', 18, 'ethereum', 3200.0),
        'USDC': TokenInfo('USDC', '0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48', 6, 'ethereum', 1.0),
        'USDT': TokenInfo('USDT', '0xdAC17F958D2ee523a2206206994597C13D831ec7', 6, 'ethereum', 1.0),
        'DAI': TokenInfo('DAI', '0x6B175474E89094C44Da98b954EedeAC495271d0F', 18, 'ethereum', 1.0),
        'WBTC': TokenInfo('WBTC', '0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599', 8, 'ethereum', 97500.0),
        'LINK': TokenInfo('LINK', '0x514910771AF9Ca656af840dff83E8264EcF986CA', 18, 'ethereum', 22.0),
        'UNI': TokenInfo('UNI', '0x1f9840a85d5aF5bf1D1762F925BDADdC4201F984', 18, 'ethereum', 15.0),
        'AAVE': TokenInfo('AAVE', '0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9', 18, 'ethereum', 320.0),
        'CRV': TokenInfo('CRV', '0xD533a949740bb3306d119CC777fa900bA034cd52', 18, 'ethereum', 1.2),
        'SUSHI': TokenInfo('SUSHI', '0x6B3595068778DD592e39A122f4f5a5cF09C90fE2', 18, 'ethereum', 1.8),
    }

    def __init__(self, use_mock: bool = True, eth_price: float = 3200.0):
        self.use_mock = use_mock
        self.eth_price = eth_price
        self.gas_price_gwei = 30.0
        self.clients: Dict[str, Any] = {}
        self.quote_history: List[AggregatedResult] = []
        self._setup_clients()

    def _setup_clients(self):
        """Initialize DEX clients."""
        if self.use_mock:
            self.clients = {
                'uniswap_v3': None,
                'sushiswap': None,
                'curve': None,
                '1inch': None,
            }
        else:
            self.clients = {
                'uniswap_v3': UniswapClient(),
                'sushiswap': SushiSwapClient(),
                'curve': CurveClient(),
                '1inch': OneInchClient(),
            }

    def get_token_info(self, symbol: str) -> Optional[TokenInfo]:
        """Get token information by symbol."""
        return self.POPULAR_TOKENS.get(symbol.upper())

    def get_quote(self, input_token: str, output_token: str, amount: float) -> AggregatedResult:
        """Get quotes from all available DEXs."""
        quotes = []

        for dex_name in self.clients:
            try:
                if self.use_mock:
                    quote = self._get_mock_quote(dex_name, input_token, output_token, amount)
                else:
                    quote = self._get_real_quote(dex_name, input_token, output_token, amount)

                if quote:
                    quotes.append(quote)
            except Exception as e:
                logger.warning(f"Failed to get quote from {dex_name}: {e}")

        best = None
        if quotes:
            valid_quotes = [q for q in quotes if q.net_output > 0]
            if valid_quotes:
                best = max(valid_quotes, key=lambda q: q.net_output)

        result = AggregatedResult(
            input_token=input_token.upper(),
            output_token=output_token.upper(),
            input_amount=amount,
            quotes=quotes,
            best_quote=best,
        )

        self.quote_history.append(result)
        if len(self.quote_history) > 1000:
            self.quote_history = self.quote_history[-1000:]

        return result

    def _get_mock_quote(self, dex: str, input_token: str, output_token: str, amount: float) -> Optional[DEXQuote]:
        """Generate mock quote for testing."""
        input_info = self.POPULAR_TOKENS.get(input_token.upper())
        output_info = self.POPULAR_TOKENS.get(output_token.upper())

        if not input_info or not output_info:
            return None

        base_rate = input_info.price_usd / output_info.price_usd if output_info.price_usd > 0 else 1.0

        dex_slippage = {
            'uniswap_v3': 0.001,
            'sushiswap': 0.002,
            'curve': 0.0005,
            '1inch': 0.001,
        }

        dex_gas = {
            'uniswap_v3': 150000,
            'sushiswap': 180000,
            'curve': 250000,
            '1inch': 200000,
        }

        slippage = dex_slippage.get(dex, 0.002)
        gas_units = dex_gas.get(dex, 200000)

        price_impact = min(amount * 0.00001, 0.05)
        price_impact += random.uniform(-0.005, 0.005)

        output_amount = amount * base_rate * (1 - slippage - price_impact)
        output_amount *= (1 + random.uniform(-0.002, 0.002))

        gas_cost_eth = (gas_units * self.gas_price_gwei * 1e-9)
        gas_cost_usd = gas_cost_eth * self.eth_price

        route = [input_token.upper()]
        if dex in ('1inch', 'curve') and random.random() > 0.5:
            route.append('USDC')
        route.append(output_token.upper())

        return DEXQuote(
            dex=dex,
            input_token=input_token.upper(),
            output_token=output_token.upper(),
            input_amount=amount,
            output_amount=output_amount,
            price=base_rate * (1 - slippage),
            price_impact=price_impact,
            gas_estimate=gas_units,
            gas_cost_usd=gas_cost_usd,
            route=route,
            slippage=slippage,
        )

    def _get_real_quote(self, dex: str, input_token: str, output_token: str, amount: float) -> Optional[DEXQuote]:
        """Get real quote from a DEX client."""
        client = self.clients.get(dex)
        if not client:
            return None

        input_info = self.POPULAR_TOKENS.get(input_token.upper())
        output_info = self.POPULAR_TOKENS.get(output_token.upper())
        if not input_info or not output_info:
            return None

        try:
            data = client.get_quote(input_info.address, output_info.address, amount, input_info.decimals)
            if data:
                return DEXQuote(
                    dex=dex,
                    input_token=input_token.upper(),
                    output_token=output_token.upper(),
                    input_amount=amount,
                    output_amount=data.get('output_amount', 0),
                    price=data.get('price', 0),
                    price_impact=data.get('price_impact', 0),
                    gas_estimate=data.get('gas_estimate', 200000),
                    gas_cost_usd=data.get('gas_cost_usd', 0),
                    route=data.get('route', [input_token.upper(), output_token.upper()]),
                )
        except Exception as e:
            logger.error(f"Real quote failed from {dex}: {e}")

        return None

    def find_best_route(self, input_token: str, output_token: str, amount: float,
                        max_hops: int = 3) -> Optional[Route]:
        """Find the optimal multi-hop route through DEXs."""
        router = SwapRouter(list(self.clients.keys()))
        return router.find_best_route(
            input_token=input_token,
            output_token=output_token,
            amount=amount,
            aggregator=self,
            max_hops=max_hops,
        )

    def compare_dexs(self, pairs: List[Tuple[str, str]], amount: float = 1.0) -> Dict[str, Any]:
        """Compare DEX performance across multiple token pairs."""
        comparison = {
            'amount': amount,
            'pairs': [],
            'dex_scores': {dex: {'wins': 0, 'total_output': 0} for dex in self.clients},
        }

        for input_token, output_token in pairs:
            result = self.get_quote(input_token, output_token, amount)
            pair_data = {
                'pair': f"{input_token}/{output_token}",
                'best_dex': result.best_dex,
                'savings_pct': result.savings_pct,
                'quotes': {q.dex: q.net_output for q in result.quotes},
            }
            comparison['pairs'].append(pair_data)

            if result.best_dex:
                comparison['dex_scores'][result.best_dex]['wins'] += 1
                comparison['dex_scores'][result.best_dex]['total_output'] += result.best_quote.net_output

        return comparison

    def get_stats(self) -> Dict[str, Any]:
        """Get aggregator statistics."""
        if not self.quote_history:
            return {'total_queries': 0}

        dex_wins = {}
        for result in self.quote_history:
            if result.best_dex:
                dex_wins[result.best_dex] = dex_wins.get(result.best_dex, 0) + 1

        avg_savings = sum(r.savings_pct for r in self.quote_history) / len(self.quote_history)

        return {
            'total_queries': len(self.quote_history),
            'dex_win_rate': {dex: count / len(self.quote_history) * 100 for dex, count in dex_wins.items()},
            'avg_savings_pct': avg_savings,
            'supported_tokens': len(self.POPULAR_TOKENS),
            'connected_dexs': len(self.clients),
        }


def format_amount(value: float, decimals: int = 6) -> str:
    """Format amount with appropriate precision."""
    if value >= 1_000_000:
        return f"{value/1_000_000:,.2f}M"
    elif value >= 1_000:
        return f"{value:,.2f}"
    elif value >= 1:
        return f"{value:.4f}"
    else:
        return f"{value:.8f}"


def main():
    """Demo: compare DEX prices for popular token pairs."""
    print("=" * 65)
    print("MiMo DEX Aggregator - Best Swap Rate Finder")
    print("=" * 65)

    aggregator = DEXAggregator(use_mock=True)

    test_pairs = [
        ("ETH", "USDC"),
        ("WBTC", "ETH"),
        ("ETH", "DAI"),
        ("LINK", "ETH"),
        ("USDC", "ETH"),
    ]

    print(f"\nComparing DEX prices for {len(test_pairs)} token pairs...")
    print(f"Input amount: 1.0 token each\n")

    for input_token, output_token in test_pairs:
        result = aggregator.get_quote(input_token, output_token, 1.0)

        print(f"{'─' * 55}")
        print(f"Swap: {result.input_amount} {result.input_token} → {result.output_token}")
        print(f"  Quotes:")
        for quote in sorted(result.quotes, key=lambda q: q.net_output, reverse=True):
            marker = "👑" if quote == result.best_quote else "  "
            print(f"  {marker} {quote.dex:<14}: {format_amount(quote.output_amount)} {output_token} "
                  f"(impact: {quote.price_impact*100:.2f}%, gas: ${quote.gas_cost_usd:.2f})")

        if result.best_quote:
            print(f"  Best: {result.best_dex} → {format_amount(result.best_quote.net_output)} {output_token} (after gas)")
            if result.savings_pct > 0:
                print(f"  💰 Savings: {result.savings_pct:.3f}% vs worst quote")

    print(f"\n{'=' * 65}")
    print("DEX Performance Comparison:")
    comparison = aggregator.compare_dexs(test_pairs, amount=1.0)
    for dex, scores in comparison['dex_scores'].items():
        print(f"  {dex:<14}: {scores['wins']} wins")

    print(f"\nAggregator Stats:")
    stats = aggregator.get_stats()
    for key, value in stats.items():
        if isinstance(value, dict):
            print(f"  {key}:")
            for k, v in value.items():
                print(f"    {k}: {v}")
        else:
            print(f"  {key}: {value}")

    print(f"\nAggregator demo complete.")


if __name__ == "__main__":
    main()

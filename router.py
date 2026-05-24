#!/usr/bin/env python3
"""
MiMo DEX Aggregator - Swap routing engine.
Finds optimal routes through DEXs for token swaps.
"""

import logging
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field
from datetime import datetime

logger = logging.getLogger(__name__)


@dataclass
class RouteHop:
    """A single hop in a swap route."""
    dex: str
    token_in: str
    token_out: str
    amount_in: float
    amount_out: float
    price: float
    price_impact: float
    gas_cost: float

    @property
    def effective_rate(self) -> float:
        """Effective exchange rate for this hop."""
        if self.amount_in > 0:
            return self.amount_out / self.amount_in
        return 0.0


@dataclass
class Route:
    """A complete swap route with one or more hops."""
    hops: List[RouteHop]
    input_token: str
    output_token: str
    input_amount: float
    output_amount: float
    total_gas_cost: float
    total_price_impact: float
    timestamp: datetime = field(default_factory=datetime.utcnow)

    @property
    def num_hops(self) -> int:
        return len(self.hops)

    @property
    def net_output(self) -> float:
        """Output amount after gas costs."""
        return self.output_amount - self.total_gas_cost

    @property
    def effective_rate(self) -> float:
        """Overall effective exchange rate."""
        if self.input_amount > 0:
            return self.output_amount / self.input_amount
        return 0.0

    @property
    def net_rate(self) -> float:
        """Net exchange rate after gas costs."""
        if self.input_amount > 0:
            return self.net_output / self.input_amount
        return 0.0

    @property
    def dex_path(self) -> List[str]:
        """List of DEXs used in the route."""
        return [hop.dex for hop in self.hops]

    @property
    def token_path(self) -> List[str]:
        """List of tokens in the route."""
        if not self.hops:
            return []
        path = [self.hops[0].token_in]
        for hop in self.hops:
            path.append(hop.token_out)
        return path

    def to_dict(self) -> Dict[str, Any]:
        return {
            'input_token': self.input_token,
            'output_token': self.output_token,
            'input_amount': self.input_amount,
            'output_amount': self.output_amount,
            'net_output': self.net_output,
            'effective_rate': self.effective_rate,
            'net_rate': self.net_rate,
            'num_hops': self.num_hops,
            'total_gas_cost': self.total_gas_cost,
            'total_price_impact': self.total_price_impact,
            'dex_path': self.dex_path,
            'token_path': self.token_path,
            'hops': [
                {
                    'dex': hop.dex,
                    'token_in': hop.token_in,
                    'token_out': hop.token_out,
                    'amount_in': hop.amount_in,
                    'amount_out': hop.amount_out,
                    'price': hop.price,
                    'price_impact': hop.price_impact,
                    'gas_cost': hop.gas_cost,
                }
                for hop in self.hops
            ],
        }


@dataclass
class SwapQuote:
    """A complete swap quote with routing information."""
    input_token: str
    output_token: str
    input_amount: float
    output_amount: float
    route: Route
    dex: str
    slippage: float
    deadline_seconds: int = 1800
    gas_estimate: float = 0.0
    gas_price_gwei: float = 30.0
    eth_price: float = 3200.0

    @property
    def gas_cost_usd(self) -> float:
        """Estimated gas cost in USD."""
        return self.gas_estimate * self.gas_price_gwei * 1e-9 * self.eth_price

    @property
    def net_output(self) -> float:
        """Output after gas costs."""
        return self.output_amount - self.gas_cost_usd

    @property
    def minimum_output(self) -> float:
        """Minimum output with slippage tolerance."""
        return self.output_amount * (1 - self.slippage)

    @property
    def price(self) -> float:
        """Exchange rate."""
        if self.input_amount > 0:
            return self.output_amount / self.input_amount
        return 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            'input_token': self.input_token,
            'output_token': self.output_token,
            'input_amount': self.input_amount,
            'output_amount': self.output_amount,
            'minimum_output': self.minimum_output,
            'net_output': self.net_output,
            'price': self.price,
            'dex': self.dex,
            'slippage': self.slippage,
            'gas_estimate': self.gas_estimate,
            'gas_cost_usd': self.gas_cost_usd,
            'route': self.route.to_dict(),
        }


class SwapRouter:
    """Finds optimal swap routes through multiple DEXs."""

    INTERMEDIARY_TOKENS = ['USDC', 'USDT', 'DAI', 'WETH', 'ETH']

    def __init__(self, dexs: List[str]):
        self.dexs = dexs
        self.route_cache: Dict[str, Route] = {}
        self.cache_ttl = 300  # 5 minutes

    def find_best_route(
        self,
        input_token: str,
        output_token: str,
        amount: float,
        aggregator,
        max_hops: int = 3,
        slippage: float = 0.005,
    ) -> Optional[Route]:
        """Find the best route for a token swap."""
        routes = []

        direct = self._find_direct_routes(input_token, output_token, amount, aggregator)
        routes.extend(direct)

        if max_hops >= 2:
            for intermediary in self.INTERMEDIARY_TOKENS:
                if intermediary == input_token or intermediary == output_token:
                    continue
                multi_hop = self._find_multi_hop_route(
                    input_token, output_token, intermediary, amount, aggregator
                )
                if multi_hop:
                    routes.append(multi_hop)

        if not routes:
            return None

        valid_routes = [r for r in routes if r.net_output > 0]
        if not valid_routes:
            return routes[0] if routes else None

        best = max(valid_routes, key=lambda r: r.net_output)
        logger.info(f"Best route: {' → '.join(best.token_path)} via {', '.join(best.dex_path)}")
        return best

    def _find_direct_routes(
        self,
        input_token: str,
        output_token: str,
        amount: float,
        aggregator,
    ) -> List[Route]:
        """Find direct (single-hop) routes."""
        routes = []

        result = aggregator.get_quote(input_token, output_token, amount)
        for quote in result.quotes:
            if quote.net_output <= 0:
                continue

            hop = RouteHop(
                dex=quote.dex,
                token_in=input_token.upper(),
                token_out=output_token.upper(),
                amount_in=amount,
                amount_out=quote.output_amount,
                price=quote.price,
                price_impact=quote.price_impact,
                gas_cost=quote.gas_cost_usd,
            )

            route = Route(
                hops=[hop],
                input_token=input_token.upper(),
                output_token=output_token.upper(),
                input_amount=amount,
                output_amount=quote.output_amount,
                total_gas_cost=quote.gas_cost_usd,
                total_price_impact=quote.price_impact,
            )
            routes.append(route)

        return routes

    def _find_multi_hop_route(
        self,
        input_token: str,
        output_token: str,
        intermediary: str,
        amount: float,
        aggregator,
    ) -> Optional[Route]:
        """Find a multi-hop route through an intermediary token."""
        result1 = aggregator.get_quote(input_token, intermediary, amount)
        if not result1.best_quote or result1.best_quote.net_output <= 0:
            return None

        intermediate_amount = result1.best_quote.output_amount
        result2 = aggregator.get_quote(intermediary, output_token, intermediate_amount)
        if not result2.best_quote or result2.best_quote.net_output <= 0:
            return None

        hop1 = RouteHop(
            dex=result1.best_quote.dex,
            token_in=input_token.upper(),
            token_out=intermediary.upper(),
            amount_in=amount,
            amount_out=result1.best_quote.output_amount,
            price=result1.best_quote.price,
            price_impact=result1.best_quote.price_impact,
            gas_cost=result1.best_quote.gas_cost_usd,
        )

        hop2 = RouteHop(
            dex=result2.best_quote.dex,
            token_in=intermediary.upper(),
            token_out=output_token.upper(),
            amount_in=intermediate_amount,
            amount_out=result2.best_quote.output_amount,
            price=result2.best_quote.price,
            price_impact=result2.best_quote.price_impact,
            gas_cost=result2.best_quote.gas_cost_usd,
        )

        total_gas = hop1.gas_cost + hop2.gas_cost
        total_impact = hop1.price_impact + hop2.price_impact

        route = Route(
            hops=[hop1, hop2],
            input_token=input_token.upper(),
            output_token=output_token.upper(),
            input_amount=amount,
            output_amount=result2.best_quote.output_amount,
            total_gas_cost=total_gas,
            total_price_impact=total_impact,
        )

        return route

    def get_route_analysis(self, route: Route) -> Dict[str, Any]:
        """Analyze a route for optimization opportunities."""
        analysis = {
            'route': route.token_path,
            'dexs': route.dex_path,
            'num_hops': route.num_hops,
            'total_output': route.output_amount,
            'net_output': route.net_output,
            'total_gas': route.total_gas_cost,
            'total_impact': route.total_price_impact,
            'concerns': [],
        }

        if route.total_price_impact > 0.05:
            analysis['concerns'].append(f"High price impact: {route.total_price_impact*100:.2f}%")

        if route.total_gas_cost > route.output_amount * 0.1:
            analysis['concerns'].append(f"Gas costs are {route.total_gas_cost/route.output_amount*100:.1f}% of output")

        if route.num_hops > 3:
            analysis['concerns'].append(f"Many hops ({route.num_hops}) increase risk and gas")

        dex_set = set(route.dex_path)
        if len(dex_set) > 1:
            analysis['note'] = "Multi-DEX route may provide better execution"

        return analysis


class SplitRouter:
    """Routes large orders by splitting across multiple DEXs."""

    def __init__(self, min_split_amount: float = 10000.0):
        self.min_split_amount = min_split_amount

    def should_split(self, amount: float, price_impact: float) -> bool:
        """Determine if an order should be split."""
        return amount >= self.min_split_amount and price_impact > 0.01

    def calculate_splits(
        self,
        input_token: str,
        output_token: str,
        amount: float,
        available_quotes: List[Dict[str, Any]],
        num_splits: int = 3,
    ) -> List[Dict[str, Any]]:
        """Calculate how to split an order across DEXs."""
        if not available_quotes:
            return []

        sorted_quotes = sorted(available_quotes, key=lambda q: q.get('net_output', 0), reverse=True)
        top_dexs = sorted_quotes[:num_splits]

        total_weight = sum(1.0 / (i + 1) for i in range(len(top_dexs)))

        splits = []
        remaining = amount
        for i, quote in enumerate(top_dexs):
            weight = (1.0 / (i + 1)) / total_weight
            split_amount = amount * weight

            if i == len(top_dexs) - 1:
                split_amount = remaining

            splits.append({
                'dex': quote.get('dex', 'unknown'),
                'amount': split_amount,
                'percentage': weight * 100,
                'expected_output': quote.get('net_output', 0) * weight,
            })
            remaining -= split_amount

        return splits

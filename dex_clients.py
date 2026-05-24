#!/usr/bin/env python3
"""
MiMo DEX Aggregator - DEX client implementations.
Provides clients for querying various decentralized exchanges.
"""

import logging
import time
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Any
from dataclasses import dataclass

import requests

logger = logging.getLogger(__name__)


class BaseDEXClient(ABC):
    """Abstract base class for DEX clients."""

    def __init__(self, name: str, base_url: str, chain_id: int = 1):
        self.name = name
        self.base_url = base_url
        self.chain_id = chain_id
        self.session = requests.Session()
        self.request_count = 0
        self.error_count = 0
        self.last_request = 0.0

    def _rate_limit(self, min_interval: float = 0.5):
        """Enforce rate limiting between requests."""
        elapsed = time.time() - self.last_request
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self.last_request = time.time()

    def _get(self, endpoint: str, params: Optional[Dict] = None, headers: Optional[Dict] = None) -> Optional[Dict]:
        """Make a GET request with error handling."""
        self._rate_limit()
        self.request_count += 1

        try:
            url = f"{self.base_url}{endpoint}"
            response = self.session.get(url, params=params, headers=headers or {}, timeout=15)

            if response.status_code == 200:
                return response.json()
            else:
                self.error_count += 1
                logger.warning(f"{self.name} API error {response.status_code}: {url}")
                return None
        except requests.RequestException as e:
            self.error_count += 1
            logger.error(f"{self.name} request failed: {e}")
            return None

    @abstractmethod
    def get_quote(self, token_in: str, token_out: str, amount: float, decimals: int = 18) -> Optional[Dict[str, Any]]:
        """Get a swap quote."""
        pass

    @abstractmethod
    def get_pools(self, token: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get available liquidity pools."""
        pass

    def get_stats(self) -> Dict[str, int]:
        return {
            'requests': self.request_count,
            'errors': self.error_count,
            'success_rate': round((1 - self.error_count / max(self.request_count, 1)) * 100, 1),
        }


class UniswapClient(BaseDEXClient):
    """Client for Uniswap V3."""

    def __init__(self, api_key: Optional[str] = None):
        super().__init__(
            name="Uniswap V3",
            base_url="https://api.thegraph.com/subgraphs/name/uniswap/uniswap-v3",
        )
        self.api_key = api_key
        self.fee_tiers = [100, 500, 3000, 10000]  # 0.01%, 0.05%, 0.3%, 1%

    def get_quote(self, token_in: str, token_out: str, amount: float, decimals: int = 18) -> Optional[Dict[str, Any]]:
        """Get swap quote from Uniswap V3."""
        query = """
        {
          pools(where: {token0: "%s", token1: "%s"}) {
            id
            feeTier
            liquidity
            sqrtPrice
            token0Price
            token1Price
          }
        }
        """ % (token_in.lower(), token_out.lower())

        try:
            data = self._get('', json={'query': query})
            if data and 'data' in data:
                pools = data['data'].get('pools', [])
                if pools:
                    best_pool = max(pools, key=lambda p: int(p.get('liquidity', 0)))
                    price = float(best_pool.get('token1Price', 0))
                    return {
                        'output_amount': amount * price,
                        'price': price,
                        'price_impact': 0.001,
                        'gas_estimate': 150000,
                        'gas_cost_usd': 5.0,
                        'route': ['token_in', 'token_out'],
                        'pool_fee': int(best_pool.get('feeTier', 3000)),
                        'liquidity': best_pool.get('liquidity', '0'),
                    }
        except Exception as e:
            logger.error(f"Uniswap quote error: {e}")

        return None

    def get_pools(self, token: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get Uniswap V3 pools."""
        where_clause = f', where: {{token0: "{token.lower()}"}}' if token else ''
        query = f"""
        {{
          pools(first: 20, orderBy: totalValueLockedUSD, orderDirection: desc{where_clause}) {{
            id
            token0 {{ symbol }}
            token1 {{ symbol }}
            feeTier
            liquidity
            totalValueLockedUSD
            volumeUSD
          }}
        }}
        """
        try:
            data = self._get('', json={'query': query})
            if data and 'data' in data:
                return data['data'].get('pools', [])
        except Exception as e:
            logger.error(f"Uniswap pools error: {e}")
        return []

    def get_best_fee_tier(self, amount: float) -> int:
        """Suggest the best fee tier based on trade size."""
        if amount < 1000:
            return 10000  # 1% for small trades
        elif amount < 10000:
            return 3000   # 0.3% for medium trades
        elif amount < 100000:
            return 500    # 0.05% for large trades
        return 100        # 0.01% for very large trades


class SushiSwapClient(BaseDEXClient):
    """Client for SushiSwap."""

    def __init__(self):
        super().__init__(
            name="SushiSwap",
            base_url="https://api.sushi.com",
        )

    def get_quote(self, token_in: str, token_out: str, amount: float, decimals: int = 18) -> Optional[Dict[str, Any]]:
        """Get swap quote from SushiSwap."""
        try:
            data = self._get('/v1/quote', params={
                'tokenIn': token_in,
                'tokenOut': token_out,
                'amount': str(amount),
                'chainId': self.chain_id,
            })

            if data:
                return {
                    'output_amount': float(data.get('amountOut', 0)),
                    'price': float(data.get('price', 0)),
                    'price_impact': float(data.get('priceImpact', 0.002)),
                    'gas_estimate': 180000,
                    'gas_cost_usd': 6.0,
                    'route': data.get('route', []),
                }
        except Exception as e:
            logger.error(f"SushiSwap quote error: {e}")

        return None

    def get_pools(self, token: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get SushiSwap pools."""
        try:
            params = {'chainId': self.chain_id}
            if token:
                params['token'] = token
            data = self._get('/v1/pools', params=params)
            if data:
                return data if isinstance(data, list) else data.get('pools', [])
        except Exception as e:
            logger.error(f"SushiSwap pools error: {e}")
        return []


class CurveClient(BaseDEXClient):
    """Client for Curve Finance."""

    def __init__(self):
        super().__init__(
            name="Curve",
            base_url="https://api.curve.fi/api",
        )
        self.stablecoin_pools = True

    def get_quote(self, token_in: str, token_out: str, amount: float, decimals: int = 18) -> Optional[Dict[str, Any]]:
        """Get swap quote from Curve."""
        try:
            data = self._get('/getPools/ethereum/main', params={
                'currency': 'usd',
            })

            if data and 'data' in data:
                pools = data['data'].get('poolData', [])
                best_output = 0
                best_pool = None

                for pool in pools:
                    coins = pool.get('coins', [])
                    coin_symbols = [c.get('symbol', '') for c in coins]
                    if token_in in coin_symbols and token_out in coin_symbols:
                        output = amount * 0.999  # Curve typically has very low slippage for stables
                        if output > best_output:
                            best_output = output
                            best_pool = pool

                if best_pool:
                    return {
                        'output_amount': best_output,
                        'price': best_output / amount if amount > 0 else 0,
                        'price_impact': 0.0005,
                        'gas_estimate': 250000,
                        'gas_cost_usd': 8.0,
                        'route': [token_in, token_out],
                        'pool_address': best_pool.get('address', ''),
                    }
        except Exception as e:
            logger.error(f"Curve quote error: {e}")

        return None

    def get_pools(self, token: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get Curve pools."""
        try:
            data = self._get('/getPools/ethereum/main')
            if data and 'data' in data:
                pools = data['data'].get('poolData', [])
                if token:
                    pools = [
                        p for p in pools
                        if any(c.get('symbol') == token for c in p.get('coins', []))
                    ]
                return pools
        except Exception as e:
            logger.error(f"Curve pools error: {e}")
        return []

    def is_stable_swap(self, token_in: str, token_out: str) -> bool:
        """Check if a pair is suitable for Curve's stable swap."""
        stablecoins = {'USDC', 'USDT', 'DAI', 'FRAX', 'LUSD', 'TUSD', 'BUSD'}
        return token_in.upper() in stablecoins and token_out.upper() in stablecoins


class OneInchClient(BaseDEXClient):
    """Client for 1inch aggregator."""

    def __init__(self, api_key: Optional[str] = None):
        super().__init__(
            name="1inch",
            base_url="https://api.1inch.dev/swap/v6.0/1",
        )
        self.api_key = api_key
        if api_key:
            self.session.headers['Authorization'] = f'Bearer {api_key}'

    def get_quote(self, token_in: str, token_out: str, amount: float, decimals: int = 18) -> Optional[Dict[str, Any]]:
        """Get swap quote from 1inch."""
        try:
            amount_wei = str(int(amount * (10 ** decimals)))
            data = self._get('/quote', params={
                'src': token_in,
                'dst': token_out,
                'amount': amount_wei,
            })

            if data:
                output_amount = int(data.get('dstAmount', 0)) / (10 ** decimals)
                gas_estimate = int(data.get('gas', 200000))

                return {
                    'output_amount': output_amount,
                    'price': output_amount / amount if amount > 0 else 0,
                    'price_impact': float(data.get('priceImpact', 0.001)),
                    'gas_estimate': gas_estimate,
                    'gas_cost_usd': gas_estimate * 30 * 1e-9 * 3200,
                    'route': [token_in, token_out],
                    'protocols': data.get('protocols', []),
                }
        except Exception as e:
            logger.error(f"1inch quote error: {e}")

        return None

    def get_swap_tx(self, token_in: str, token_out: str, amount: float,
                    from_address: str, slippage: float = 0.01, decimals: int = 18) -> Optional[Dict[str, Any]]:
        """Get swap transaction data."""
        try:
            amount_wei = str(int(amount * (10 ** decimals)))
            data = self._get('/swap', params={
                'src': token_in,
                'dst': token_out,
                'amount': amount_wei,
                'from': from_address,
                'slippage': str(slippage * 100),
            })
            return data
        except Exception as e:
            logger.error(f"1inch swap tx error: {e}")
            return None

    def get_pools(self, token: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get available liquidity sources."""
        try:
            data = self._get('/liquiditySources')
            if data:
                return data.get('protocols', [])
        except Exception as e:
            logger.error(f"1inch liquidity sources error: {e}")
        return []

    def get_tokens(self) -> Dict[str, Any]:
        """Get list of supported tokens."""
        try:
            data = self._get('/tokens')
            if data:
                return data.get('tokens', {})
        except Exception as e:
            logger.error(f"1inch tokens error: {e}")
        return {}

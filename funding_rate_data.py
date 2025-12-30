"""
Binance Perpetual Futures Funding Rate Collector
=================================================

Collects historical funding rates from Binance Futures API.
Funding rates are a microstructure signal that captures:
- Market positioning (longs vs shorts imbalance)
- Carrying cost of perpetual futures
- Market stress (extreme rates indicate liquidation cascades)

API: GET /fapi/v1/fundingRate (no authentication required)
"""

import pandas as pd
import numpy as np
import requests
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from pathlib import Path

import config


class FundingRateCollector:
    """Collect historical funding rates from Binance Futures API."""

    BASE_URL = "https://fapi.binance.com"
    RATE_LIMIT_DELAY = 0.2  # seconds between requests

    # Binance perpetual futures symbols
    SYMBOL_MAP = {
        'BTC': 'BTCUSDT',
        'ETH': 'ETHUSDT',
        'XRP': 'XRPUSDT',
        'BNB': 'BNBUSDT',
        'LTC': 'LTCUSDT',
        'ADA': 'ADAUSDT',
        'SOL': 'SOLUSDT',
        'DOGE': 'DOGEUSDT',
    }

    def __init__(self, data_dir: Optional[Path] = None):
        """Initialize collector.

        Args:
            data_dir: Directory to cache collected data
        """
        self.data_dir = data_dir or Path(config.DATA_DIR) / 'funding_rates'
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _symbol_to_binance(self, symbol: str) -> str:
        """Convert symbol to Binance futures format."""
        symbol = symbol.upper()
        if symbol in self.SYMBOL_MAP:
            return self.SYMBOL_MAP[symbol]
        return f"{symbol}USDT"

    def collect_funding_rate(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        use_cache: bool = True
    ) -> pd.DataFrame:
        """
        Collect historical funding rates for a symbol.

        Binance funding rates are settled every 8 hours (00:00, 08:00, 16:00 UTC).
        API returns up to 1000 records per request.

        Args:
            symbol: Asset symbol (e.g., 'BTC', 'ETH')
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)
            use_cache: Whether to use cached data if available

        Returns:
            DataFrame with columns: timestamp, symbol, funding_rate, funding_rate_annualized
        """
        binance_symbol = self._symbol_to_binance(symbol)

        # Check cache
        cache_file = self.data_dir / f"{binance_symbol}_{start_date}_{end_date}.csv"
        if use_cache and cache_file.exists():
            print(f"  Loading {symbol} funding rates from cache...")
            df = pd.read_csv(cache_file, parse_dates=['timestamp'], index_col='timestamp')
            return df

        print(f"Collecting {symbol} ({binance_symbol}) funding rates...")
        print(f"  Period: {start_date} to {end_date}")

        # Convert dates to timestamps (milliseconds)
        start_ts = int(pd.to_datetime(start_date).timestamp() * 1000)
        end_ts = int(pd.to_datetime(end_date).timestamp() * 1000)

        all_data = []
        current_ts = start_ts

        while current_ts < end_ts:
            try:
                # API request
                params = {
                    'symbol': binance_symbol,
                    'startTime': current_ts,
                    'endTime': end_ts,
                    'limit': 1000  # Max per request
                }

                response = requests.get(
                    f"{self.BASE_URL}/fapi/v1/fundingRate",
                    params=params
                )

                if response.status_code != 200:
                    print(f"  Error: {response.status_code} - {response.text}")
                    break

                data = response.json()

                if not data:
                    break

                all_data.extend(data)

                # Update cursor to last timestamp + 1
                last_ts = data[-1]['fundingTime']
                current_ts = last_ts + 1

                # Progress indicator
                progress_date = pd.to_datetime(last_ts, unit='ms').strftime('%Y-%m-%d')
                print(f"  Fetched through {progress_date} ({len(all_data)} records)")

                # Rate limiting
                time.sleep(self.RATE_LIMIT_DELAY)

            except Exception as e:
                print(f"  Error: {e}")
                break

        if not all_data:
            print(f"  No funding rate data available for {symbol}")
            return pd.DataFrame()

        # Convert to DataFrame
        df = pd.DataFrame(all_data)
        df['timestamp'] = pd.to_datetime(df['fundingTime'], unit='ms')
        df['funding_rate'] = df['fundingRate'].astype(float)

        # Annualized funding rate (3 settlements per day * 365 days)
        df['funding_rate_annualized'] = df['funding_rate'] * 3 * 365 * 100  # As percentage

        # Add symbol column
        df['symbol'] = symbol.upper()

        # Select and order columns
        df = df[['timestamp', 'symbol', 'funding_rate', 'funding_rate_annualized']]
        df.set_index('timestamp', inplace=True)
        df.sort_index(inplace=True)

        print(f"  Collected {len(df)} funding rate observations")
        print(f"  Mean funding rate: {df['funding_rate'].mean()*100:.4f}%")
        print(f"  Std funding rate:  {df['funding_rate'].std()*100:.4f}%")

        # Cache results
        df.to_csv(cache_file)

        return df

    def collect_multiple_symbols(
        self,
        symbols: List[str],
        start_date: str,
        end_date: str
    ) -> pd.DataFrame:
        """
        Collect funding rates for multiple symbols.

        Args:
            symbols: List of symbols
            start_date: Start date
            end_date: End date

        Returns:
            Combined DataFrame with all symbols
        """
        all_data = []

        for symbol in symbols:
            df = self.collect_funding_rate(symbol, start_date, end_date)
            if not df.empty:
                all_data.append(df)
            time.sleep(0.5)  # Extra delay between symbols

        if not all_data:
            return pd.DataFrame()

        combined = pd.concat(all_data)
        print(f"\nTotal: {len(combined)} funding rate observations across {len(symbols)} symbols")

        return combined

    def collect_event_window_funding(
        self,
        symbol: str,
        event_date: str,
        days_before: int = 30,
        days_after: int = 30
    ) -> pd.DataFrame:
        """
        Collect funding rates around an event.

        Args:
            symbol: Asset symbol
            event_date: Event date (YYYY-MM-DD)
            days_before: Days before event
            days_after: Days after event

        Returns:
            DataFrame with funding rates and event indicators
        """
        event_dt = pd.to_datetime(event_date)
        start_date = (event_dt - timedelta(days=days_before)).strftime('%Y-%m-%d')
        end_date = (event_dt + timedelta(days=days_after)).strftime('%Y-%m-%d')

        df = self.collect_funding_rate(symbol, start_date, end_date)

        if df.empty:
            return df

        # Add event indicators
        df['days_to_event'] = (df.index.date - event_dt.date()).astype('timedelta64[D]').astype(int)
        df['pre_event'] = df['days_to_event'] < 0
        df['post_event'] = df['days_to_event'] > 0
        df['event_day'] = df['days_to_event'] == 0

        # Compute daily aggregates (funding rate is 8-hourly)
        daily = df.resample('D').agg({
            'funding_rate': ['mean', 'std', 'min', 'max', 'sum'],
            'funding_rate_annualized': 'mean',
            'symbol': 'first',
            'pre_event': 'first',
            'post_event': 'first',
            'event_day': 'first',
            'days_to_event': 'first'
        })

        # Flatten column names
        daily.columns = [
            'funding_rate_mean', 'funding_rate_std', 'funding_rate_min',
            'funding_rate_max', 'funding_rate_daily_sum',
            'funding_rate_annualized', 'symbol', 'pre_event',
            'post_event', 'event_day', 'days_to_event'
        ]

        return daily

    def compute_funding_rate_stats(
        self,
        df: pd.DataFrame,
        event_date: str
    ) -> Dict:
        """
        Compute pre/post event funding rate statistics.

        Args:
            df: DataFrame with funding rate data (must have pre_event, post_event columns)
            event_date: Event date for reference

        Returns:
            Dictionary with pre/post statistics and significance tests
        """
        from scipy.stats import ttest_ind, mannwhitneyu

        # Split into pre/post
        pre_data = df[df['pre_event']]['funding_rate_mean'].dropna()
        post_data = df[df['post_event']]['funding_rate_mean'].dropna()

        if len(pre_data) < 5 or len(post_data) < 5:
            return {'error': 'Insufficient data for statistical tests'}

        # Basic statistics
        stats = {
            'event_date': event_date,
            'pre_mean': pre_data.mean(),
            'pre_std': pre_data.std(),
            'pre_median': pre_data.median(),
            'pre_n': len(pre_data),
            'post_mean': post_data.mean(),
            'post_std': post_data.std(),
            'post_median': post_data.median(),
            'post_n': len(post_data),
        }

        # Change metrics
        stats['mean_change'] = stats['post_mean'] - stats['pre_mean']
        stats['mean_change_pct'] = (stats['mean_change'] / abs(stats['pre_mean'])) * 100 if stats['pre_mean'] != 0 else np.nan

        # Statistical tests
        t_stat, t_pval = ttest_ind(pre_data, post_data)
        u_stat, u_pval = mannwhitneyu(pre_data, post_data, alternative='two-sided')

        stats['t_statistic'] = t_stat
        stats['t_pvalue'] = t_pval
        stats['t_significant_05'] = t_pval < 0.05
        stats['t_significant_01'] = t_pval < 0.01

        stats['mw_u_statistic'] = u_stat
        stats['mw_u_pvalue'] = u_pval
        stats['mw_significant_05'] = u_pval < 0.05

        return stats


def download_all_funding_rates():
    """Download funding rate data for all configured symbols and date range."""
    collector = FundingRateCollector()

    symbols = config.CRYPTOCURRENCIES
    start_date = config.START_DATE
    end_date = config.END_DATE

    print("=" * 60)
    print("FUNDING RATE DATA COLLECTION")
    print("=" * 60)
    print(f"Symbols: {symbols}")
    print(f"Period: {start_date} to {end_date}")
    print("=" * 60)

    df = collector.collect_multiple_symbols(
        symbols=[s.upper() for s in symbols],
        start_date=start_date,
        end_date=end_date
    )

    # Save combined dataset
    output_file = Path(config.DATA_DIR) / 'funding_rates' / 'all_funding_rates.parquet'
    df.to_parquet(output_file)
    print(f"\nSaved to {output_file}")

    return df


def analyze_event_funding_rates():
    """Analyze funding rates around pilot events."""
    collector = FundingRateCollector()
    events = config.PILOT_EVENTS

    print("\n" + "=" * 60)
    print("EVENT FUNDING RATE ANALYSIS")
    print("=" * 60)

    results = []

    for event in events:
        event_date = event['date']
        event_name = event['name']
        event_type = event['type']

        print(f"\n--- {event_name} ({event_date}) [{event_type}] ---")

        for symbol in ['BTC', 'ETH']:
            df = collector.collect_event_window_funding(
                symbol=symbol,
                event_date=event_date,
                days_before=config.EVENT_WINDOW_PRE,
                days_after=config.EVENT_WINDOW_POST
            )

            if df.empty:
                continue

            stats = collector.compute_funding_rate_stats(df, event_date)
            stats['symbol'] = symbol
            stats['event_name'] = event_name
            stats['event_type'] = event_type

            results.append(stats)

            # Print summary
            sig_indicator = "***" if stats.get('t_significant_01') else "**" if stats.get('t_significant_05') else ""
            print(f"  {symbol}: Pre={stats['pre_mean']*100:.4f}% → Post={stats['post_mean']*100:.4f}% "
                  f"(Δ={stats['mean_change']*100:+.4f}%) p={stats.get('t_pvalue', np.nan):.4f}{sig_indicator}")

    # Save results
    results_df = pd.DataFrame(results)
    output_file = config.ANALYSIS_RESULTS_DIR / 'funding_rate_event_analysis.csv'
    results_df.to_csv(output_file, index=False)
    print(f"\nResults saved to {output_file}")

    return results_df


if __name__ == "__main__":
    # Test on single symbol
    collector = FundingRateCollector()

    print("Testing Binance funding rate collection...")

    # Test basic collection
    df = collector.collect_funding_rate(
        symbol='BTC',
        start_date='2024-01-01',
        end_date='2024-01-31'
    )

    if not df.empty:
        print("\n[SUCCESS] Funding rate collection working!")
        print(f"Sample data:\n{df.head()}")
    else:
        print("\n[FAIL] No data returned - check network connection")

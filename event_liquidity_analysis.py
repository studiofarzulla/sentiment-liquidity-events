"""
Event Liquidity Analysis Module
================================

Combines funding rate data with computed liquidity metrics for
comprehensive event study analysis of cryptocurrency microstructure.

This module implements the revised methodology for Paper 2:
- Funding rates as primary microstructure signal
- Amihud/Roll/CS spreads as secondary liquidity measures
- Pre/post event statistical comparison
- Infrastructure vs Regulatory event differentiation

Usage:
    python event_liquidity_analysis.py

Output:
    - outputs/paper2/liquidity_event_results.csv
    - outputs/paper2/funding_rate_results.csv
    - outputs/paper2/combined_microstructure_analysis.csv
"""

import pandas as pd
import numpy as np
from pathlib import Path
from typing import Dict, List, Optional
from datetime import datetime, timedelta
from scipy import stats
import warnings
import requests
import time

try:
    import yfinance as yf
    YFINANCE_AVAILABLE = True
except ImportError:
    YFINANCE_AVAILABLE = False

import config
from funding_rate_data import FundingRateCollector
from liquidity_metrics import (
    compute_all_liquidity_metrics,
    compute_event_liquidity_change,
    LiquidityAnalyzer
)


class EventLiquidityStudy:
    """
    Comprehensive event study using proper liquidity metrics.

    Addresses the methodological issues in the original paper2:
    - Uses funding rates (observable, meaningful) instead of near-zero spreads
    - Uses Amihud/Roll estimators (established econometrics) instead of high-low proxy
    - Tests infrastructure vs regulatory differential response
    """

    def __init__(self):
        """Initialize event study components."""
        self.funding_collector = FundingRateCollector()
        self.liquidity_analyzer = LiquidityAnalyzer()

        # Output directories
        self.output_dir = config.OUTPUTS_DIR / 'paper2'
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def fetch_ohlcv_data(
        self,
        symbol: str,
        start_date: str,
        end_date: str
    ) -> pd.DataFrame:
        """
        Fetch OHLCV data from Binance API.

        Args:
            symbol: Asset symbol
            start_date: Start date
            end_date: End date

        Returns:
            OHLCV DataFrame
        """
        # Map to Binance symbol
        symbol_map = {
            'BTC': 'BTCUSDT',
            'ETH': 'ETHUSDT',
            'XRP': 'XRPUSDT',
            'BNB': 'BNBUSDT',
            'LTC': 'LTCUSDT',
            'ADA': 'ADAUSDT',
            'SOL': 'SOLUSDT',
        }

        binance_symbol = symbol_map.get(symbol.upper(), f"{symbol.upper()}USDT")

        # Convert dates to milliseconds
        start_ts = int(pd.to_datetime(start_date).timestamp() * 1000)
        end_ts = int(pd.to_datetime(end_date).timestamp() * 1000)

        url = "https://api.binance.com/api/v3/klines"
        all_data = []

        current_ts = start_ts

        while current_ts < end_ts:
            try:
                params = {
                    'symbol': binance_symbol,
                    'interval': '1d',
                    'startTime': current_ts,
                    'endTime': end_ts,
                    'limit': 1000
                }

                resp = requests.get(url, params=params)
                if resp.status_code != 200:
                    print(f"  Binance API error: {resp.status_code}")
                    break

                data = resp.json()
                if not data:
                    break

                all_data.extend(data)
                current_ts = data[-1][0] + 1

                time.sleep(0.1)  # Rate limiting

            except Exception as e:
                print(f"  Error fetching {symbol} OHLCV: {e}")
                break

        if not all_data:
            return pd.DataFrame()

        # Convert to DataFrame
        df = pd.DataFrame(all_data, columns=[
            'open_time', 'open', 'high', 'low', 'close', 'volume',
            'close_time', 'quote_volume', 'trades', 'taker_buy_base',
            'taker_buy_quote', 'ignore'
        ])

        df['timestamp'] = pd.to_datetime(df['open_time'], unit='ms')
        df.set_index('timestamp', inplace=True)

        # Convert to numeric
        for col in ['open', 'high', 'low', 'close', 'volume']:
            df[col] = pd.to_numeric(df[col], errors='coerce')

        return df[['open', 'high', 'low', 'close', 'volume']]

    def analyze_single_event(
        self,
        event: Dict,
        symbols: List[str] = ['BTC', 'ETH']
    ) -> Dict:
        """
        Analyze liquidity metrics for a single event.

        Args:
            event: Event dictionary with 'date', 'name', 'type', 'description'
            symbols: List of symbols to analyze

        Returns:
            Dictionary with comprehensive event analysis
        """
        event_date = event['date']
        event_name = event['name']
        event_type = event['type']

        print(f"\n{'='*60}")
        print(f"EVENT: {event_name}")
        print(f"Date: {event_date} | Type: {event_type}")
        print(f"{'='*60}")

        results = {
            'event_name': event_name,
            'event_date': event_date,
            'event_type': event_type,
            'description': event.get('description', ''),
            'symbols': {},
            'funding_rates': {},
            'liquidity_metrics': {}
        }

        # Determine date range
        event_dt = pd.to_datetime(event_date)
        start_date = (event_dt - timedelta(days=config.EVENT_WINDOW_PRE + 10)).strftime('%Y-%m-%d')
        end_date = (event_dt + timedelta(days=config.EVENT_WINDOW_POST + 10)).strftime('%Y-%m-%d')

        for symbol in symbols:
            print(f"\n--- {symbol} ---")

            # 1. Funding Rate Analysis
            print("  Collecting funding rates...")
            funding_df = self.funding_collector.collect_event_window_funding(
                symbol=symbol,
                event_date=event_date,
                days_before=config.EVENT_WINDOW_PRE,
                days_after=config.EVENT_WINDOW_POST
            )

            if not funding_df.empty:
                funding_stats = self.funding_collector.compute_funding_rate_stats(
                    funding_df, event_date
                )
                results['funding_rates'][symbol] = funding_stats

                sig = "***" if funding_stats.get('t_significant_01') else "**" if funding_stats.get('t_significant_05') else ""
                print(f"  Funding: {funding_stats.get('pre_mean', 0)*100:.4f}% → {funding_stats.get('post_mean', 0)*100:.4f}% "
                      f"(p={funding_stats.get('t_pvalue', np.nan):.4f}){sig}")

            # 2. OHLCV-based Liquidity Metrics
            print("  Collecting OHLCV data...")
            ohlcv = self.fetch_ohlcv_data(symbol, start_date, end_date)

            if not ohlcv.empty:
                metrics = compute_all_liquidity_metrics(ohlcv)
                liquidity_change = compute_event_liquidity_change(
                    metrics, event_date,
                    pre_window=config.EVENT_WINDOW_PRE,
                    post_window=config.EVENT_WINDOW_POST
                )
                results['liquidity_metrics'][symbol] = liquidity_change

                # Print key metrics
                for metric in ['amihud', 'roll_spread', 'cs_spread']:
                    key = f'{metric}_change_pct'
                    if key in liquidity_change:
                        sig = "***" if liquidity_change.get(f'{metric}_t_pval', 1) < 0.01 else \
                              "**" if liquidity_change.get(f'{metric}_t_pval', 1) < 0.05 else ""
                        print(f"  {metric}: {liquidity_change.get(key, 0):+.2f}%{sig}")

        return results

    def run_full_event_study(
        self,
        events: Optional[List[Dict]] = None,
        symbols: List[str] = ['BTC', 'ETH']
    ) -> pd.DataFrame:
        """
        Run complete event study across all events.

        Args:
            events: List of event dictionaries (uses config.PILOT_EVENTS if None)
            symbols: List of symbols to analyze

        Returns:
            DataFrame with all results
        """
        if events is None:
            events = config.PILOT_EVENTS

        print("\n" + "=" * 70)
        print("COMPREHENSIVE LIQUIDITY EVENT STUDY")
        print("=" * 70)
        print(f"Events: {len(events)}")
        print(f"Symbols: {symbols}")
        print(f"Event window: [-{config.EVENT_WINDOW_PRE}, +{config.EVENT_WINDOW_POST}] days")
        print("=" * 70)

        all_results = []

        for event in events:
            try:
                results = self.analyze_single_event(event, symbols)

                # Flatten results for DataFrame
                for symbol in symbols:
                    row = {
                        'event_name': results['event_name'],
                        'event_date': results['event_date'],
                        'event_type': results['event_type'],
                        'symbol': symbol
                    }

                    # Add funding rate stats
                    if symbol in results['funding_rates']:
                        fr = results['funding_rates'][symbol]
                        for k, v in fr.items():
                            row[f'fr_{k}'] = v

                    # Add liquidity metrics
                    if symbol in results['liquidity_metrics']:
                        lm = results['liquidity_metrics'][symbol]
                        for k, v in lm.items():
                            row[f'liq_{k}'] = v

                    all_results.append(row)

            except Exception as e:
                print(f"  Error analyzing {event['name']}: {e}")
                continue

        # Create DataFrame
        results_df = pd.DataFrame(all_results)

        # Save results
        output_file = self.output_dir / 'liquidity_event_results.csv'
        results_df.to_csv(output_file, index=False)
        print(f"\nResults saved to {output_file}")

        return results_df

    def generate_summary_statistics(self, results_df: pd.DataFrame) -> Dict:
        """
        Generate summary statistics comparing infrastructure vs regulatory events.

        Args:
            results_df: Results DataFrame from run_full_event_study

        Returns:
            Dictionary with summary statistics
        """
        print("\n" + "=" * 70)
        print("SUMMARY STATISTICS: INFRASTRUCTURE VS REGULATORY")
        print("=" * 70)

        summary = {}

        # Split by event type
        infra = results_df[results_df['event_type'] == 'Infrastructure']
        reg = results_df[results_df['event_type'] == 'Regulatory']

        # Key metrics to compare
        metrics = [
            ('fr_mean_change', 'Funding Rate Change'),
            ('liq_amihud_change_pct', 'Amihud Change (%)'),
            ('liq_roll_spread_change_pct', 'Roll Spread Change (%)'),
            ('liq_cs_spread_change_pct', 'CS Spread Change (%)'),
            ('liq_abnormal_volume_change_pct', 'Abnormal Volume Change (%)')
        ]

        for col, label in metrics:
            if col not in results_df.columns:
                continue

            infra_vals = infra[col].dropna()
            reg_vals = reg[col].dropna()

            if len(infra_vals) < 2 or len(reg_vals) < 2:
                continue

            # Statistics
            infra_mean = infra_vals.mean()
            reg_mean = reg_vals.mean()
            diff = infra_mean - reg_mean

            # Test difference
            t_stat, p_val = stats.ttest_ind(infra_vals, reg_vals)

            summary[col] = {
                'label': label,
                'infra_mean': infra_mean,
                'reg_mean': reg_mean,
                'difference': diff,
                't_stat': t_stat,
                'p_value': p_val
            }

            sig = "***" if p_val < 0.01 else "**" if p_val < 0.05 else "*" if p_val < 0.1 else ""
            print(f"\n{label}:")
            print(f"  Infrastructure: {infra_mean:+.4f}")
            print(f"  Regulatory:     {reg_mean:+.4f}")
            print(f"  Difference:     {diff:+.4f} (p={p_val:.4f}){sig}")

        # Overall hypothesis support
        print("\n" + "-" * 40)
        print("HYPOTHESIS TEST SUMMARY")
        print("-" * 40)

        n_metrics = len(summary)
        n_significant = sum(1 for v in summary.values() if v['p_value'] < 0.05)
        n_correct_direction = sum(1 for v in summary.values()
                                   if v['difference'] > 0)  # Infrastructure > Regulatory

        print(f"Metrics showing Infrastructure > Regulatory: {n_correct_direction}/{n_metrics}")
        print(f"Metrics with significant difference (p<0.05): {n_significant}/{n_metrics}")

        # Save summary
        summary_df = pd.DataFrame([
            {
                'metric': v['label'],
                'infra_mean': v['infra_mean'],
                'reg_mean': v['reg_mean'],
                'difference': v['difference'],
                't_stat': v['t_stat'],
                'p_value': v['p_value']
            }
            for k, v in summary.items()
        ])
        summary_file = self.output_dir / 'infrastructure_vs_regulatory_summary.csv'
        summary_df.to_csv(summary_file, index=False)
        print(f"\nSummary saved to {summary_file}")

        return summary


def main():
    """Run the complete event liquidity study."""
    warnings.filterwarnings('ignore', category=FutureWarning)

    study = EventLiquidityStudy()

    # Run study on pilot events
    results_df = study.run_full_event_study(
        events=config.PILOT_EVENTS,
        symbols=['BTC', 'ETH']
    )

    # Generate summary statistics
    if not results_df.empty:
        summary = study.generate_summary_statistics(results_df)

    print("\n" + "=" * 70)
    print("EVENT LIQUIDITY STUDY COMPLETE")
    print("=" * 70)
    print(f"\nOutput files:")
    print(f"  - {study.output_dir / 'liquidity_event_results.csv'}")
    print(f"  - {study.output_dir / 'infrastructure_vs_regulatory_summary.csv'}")


if __name__ == "__main__":
    main()

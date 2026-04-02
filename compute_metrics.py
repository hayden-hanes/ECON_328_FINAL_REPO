import wrds
import pandas as pd
import numpy as np

# ============================================================
# CONFIGURATION
# ============================================================

START_DATE = '2020-01-01'
END_DATE   = '2024-12-31'

SECTOR_FILES = {
    'Information Technology': 'candidates_Information_Technology.csv',
    'Industrials':            'candidates_Industrials.csv',
    'Energy':                 'candidates_Energy.csv',
    'Health Care':            'candidates_Health_Care.csv',
    'Consumer Staples':       'candidates_Consumer_Staples.csv',
    'Utilities':              'candidates_Utilities.csv',
}

# ============================================================
# CONNECT
# ============================================================

db = wrds.Connection()

# ============================================================
# STEP 1: LOAD ALL CANDIDATES, GET THEIR PERMNOS
# ============================================================

all_candidates = pd.read_csv('all_sector_candidates.csv', dtype={'gvkey': str})
gvkeys = tuple(all_candidates['gvkey'].unique())

# Map gvkey -> permno via CCM link table (keep most recent link per gvkey)
link = db.raw_sql(f"""
    SELECT gvkey, lpermno AS permno, linkenddt
    FROM crsp.ccmxpf_linktable
    WHERE gvkey IN {gvkeys}
      AND linktype IN ('LU', 'LC')
      AND linkprim IN ('P', 'C')
""")
# Keep only one permno per gvkey — prefer the most recent (NULL linkenddt = still active)
link['linkenddt'] = pd.to_datetime(link['linkenddt'], errors='coerce')
link = (link.sort_values('linkenddt', ascending=False, na_position='first')
            .drop_duplicates(subset='gvkey', keep='first')
            [['gvkey', 'permno']])

all_candidates = all_candidates.merge(link, on='gvkey', how='left')
missing = all_candidates['permno'].isna().sum()
if missing:
    print(f"Warning: {missing} firms could not be matched to a permno")

permnos = tuple(int(p) for p in all_candidates['permno'].dropna().unique())

# ============================================================
# STEP 2: PULL MONTHLY RETURNS FROM CRSP
# ============================================================

returns = db.raw_sql(f"""
    SELECT permno, date, ret
    FROM crsp.msf
    WHERE permno IN {permnos}
      AND date BETWEEN '{START_DATE}' AND '{END_DATE}'
      AND ret IS NOT NULL
""")

returns['permno'] = returns['permno'].astype(int)
print(f"Monthly return observations pulled: {len(returns)}")

# ============================================================
# STEP 3: PULL S&P 500 BENCHMARK MONTHLY RETURNS
# ============================================================

benchmark = db.raw_sql(f"""
    SELECT caldt AS date, vwretd AS sp500_ret
    FROM crsp.msp500
    WHERE caldt BETWEEN '{START_DATE}' AND '{END_DATE}'
""")

benchmark['date'] = pd.to_datetime(benchmark['date'])
print(f"Benchmark months pulled: {len(benchmark)}")

# ============================================================
# STEP 4: PULL RISK-FREE RATE
# ============================================================

rf_data = db.raw_sql(f"""
    SELECT date, rf
    FROM ff.factors_monthly
    WHERE date BETWEEN '{START_DATE}' AND '{END_DATE}'
""")

rf_data['date'] = pd.to_datetime(rf_data['date'])
rf_annual = rf_data['rf'].mean() * 12  # annualized risk-free rate
print(f"Annualized risk-free rate: {rf_annual:.4f}")

db.close()

# ============================================================
# STEP 5: ALIGN DATES FOR BENCHMARK
# ============================================================

returns['date'] = pd.to_datetime(returns['date'])
# Normalize both to month-end for joining
returns['month'] = returns['date'].dt.to_period('M')
benchmark['month'] = benchmark['date'].dt.to_period('M')

returns = returns.merge(benchmark[['month', 'sp500_ret']], on='month', how='left')

# ============================================================
# STEP 6: COMPUTE METRICS PER STOCK
# ============================================================

def compute_metrics(group, rf_annual):
    ret = group['ret'].dropna()
    sp500 = group['sp500_ret'].dropna()

    # Align lengths
    n = min(len(ret), len(sp500))
    if n < 12:
        return pd.Series({
            'expected_return':       np.nan,
            'std_dev':               np.nan,
            'sharpe_ratio':          np.nan,
            'expected_active_return': np.nan,
            'tracking_error':        np.nan,
            'information_ratio':     np.nan,
            'months_of_data':        n,
        })

    ret    = ret.values[:n]
    sp500  = sp500.values[:n]

    exp_ret    = ret.mean() * 12
    std_dev    = ret.std(ddof=1) * np.sqrt(12)
    sharpe     = (exp_ret - rf_annual) / std_dev if std_dev != 0 else np.nan

    bench_ret  = sp500.mean() * 12
    active_ret = exp_ret - bench_ret
    active_exc = ret - sp500
    tracking_err = active_exc.std(ddof=1) * np.sqrt(12)
    info_ratio   = active_ret / tracking_err if tracking_err != 0 else np.nan

    return pd.Series({
        'expected_return':        round(exp_ret, 4),
        'std_dev':                round(std_dev, 4),
        'sharpe_ratio':           round(sharpe, 4),
        'expected_active_return': round(active_ret, 4),
        'tracking_error':         round(tracking_err, 4),
        'information_ratio':      round(info_ratio, 4),
        'months_of_data':         n,
    })

metrics = (
    returns.groupby('permno')
    .apply(compute_metrics, rf_annual=rf_annual, include_groups=False)
    .reset_index()
)

metrics['permno'] = metrics['permno'].astype(int)
all_candidates['permno'] = all_candidates['permno'].astype('Int64')

# ============================================================
# STEP 7: MERGE METRICS BACK AND SAVE PER-SECTOR CSVs
# ============================================================

enriched = all_candidates.merge(metrics, on='permno', how='left')

output_cols = [
    'rank', 'ticker', 'company_name', 'sector_name',
    'market_cap_billions',
    'expected_return', 'std_dev', 'sharpe_ratio',
    'expected_active_return', 'tracking_error', 'information_ratio',
    'months_of_data', 'gvkey',
]

for sector, filename in SECTOR_FILES.items():
    sector_df = enriched[enriched['sector_name'] == sector].copy()
    sector_df = sector_df.sort_values('rank')
    out_name = filename.replace('.csv', '_metrics.csv')
    sector_df[output_cols].to_csv(out_name, index=False)
    print(f"Saved: {out_name}  ({len(sector_df)} rows)")

enriched[output_cols].to_csv('all_sector_candidates_metrics.csv', index=False)
print(f"\nCombined file saved: all_sector_candidates_metrics.csv ({len(enriched)} rows)")

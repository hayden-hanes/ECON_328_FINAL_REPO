import wrds
import pandas as pd

# ============================================================
# CONFIGURATION
# ============================================================

# Target sectors (GICS sector names as they appear in Compustat)
TARGET_SECTORS = [
    'Information Technology',
    'Industrials',
    'Energy',
    'Health Care',          # Note: GICS uses "Health Care" not "Healthcare"
    'Consumer Staples',
    'Utilities'
]

TOP_N = 20  # Number of stocks per sector by market cap

# ============================================================
# STEP 1: CONNECT TO WRDS
# ============================================================

db = wrds.Connection()  # Will prompt for your WRDS username/password

# ============================================================
# STEP 2: PULL CURRENT S&P 500 CONSTITUENTS FROM CRSP
# ============================================================
# crsp.msp500list contains historical S&P 500 membership
# We filter to currently active members (ending date is null/9999)

# Table only goes to 2024-12-31; get members active as of the latest available date
sp500_permnos = db.raw_sql("""
    SELECT DISTINCT permno
    FROM crsp.msp500list
    WHERE ending = (SELECT MAX(ending) FROM crsp.msp500list)
""")

# Map permno -> gvkey via CCM link table
ccm_links = db.raw_sql("""
    SELECT DISTINCT lpermno AS permno, gvkey
    FROM crsp.ccmxpf_linktable
    WHERE linktype IN ('LU', 'LC')
      AND linkprim IN ('P', 'C')
""")

sp500 = pd.merge(sp500_permnos, ccm_links, on='permno', how='inner')

print(f"S&P 500 permnos found: {len(sp500_permnos)}")
print(f"S&P 500 with gvkey linked: {len(sp500)} firms")

# ============================================================
# STEP 3: PULL GICS SECTOR CLASSIFICATIONS FROM COMPUSTAT
# ============================================================
# gsector is the 2-digit GICS sector code
# We also pull company name, ticker, and market cap (prcc_f * csho)

compustat = db.raw_sql("""
    SELECT 
        g.gvkey,
        g.conm        AS company_name,
        f.tic         AS ticker,
        g.gsector,
        g.gind,
        g.gsubind,
        f.prcc_f      AS price,
        f.csho        AS shares_outstanding,
        (f.prcc_f * f.csho) AS market_cap_millions
    FROM comp.company g
    JOIN comp.funda f
        ON g.gvkey = f.gvkey
    WHERE f.datadate = (
        SELECT MAX(datadate) 
        FROM comp.funda 
        WHERE gvkey = g.gvkey
          AND datadate >= CURRENT_DATE - INTERVAL '18 months'
    )
    AND f.indfmt  = 'INDL'
    AND f.datafmt = 'STD'
    AND f.popsrc  = 'D'
    AND f.consol  = 'C'
    AND f.prcc_f  IS NOT NULL
    AND f.csho    IS NOT NULL
    AND f.csho    > 0
""")

print(f"Compustat firms pulled: {len(compustat)}")

# ============================================================
# STEP 4: MAP GICS SECTOR CODES TO NAMES
# ============================================================
# GICS 2-digit sector codes
gics_map = {
    '10': 'Energy',
    '15': 'Materials',
    '20': 'Industrials',
    '25': 'Consumer Discretionary',
    '30': 'Consumer Staples',
    '35': 'Health Care',
    '40': 'Financials',
    '45': 'Information Technology',
    '50': 'Communication Services',
    '55': 'Utilities',
    '60': 'Real Estate'
}

compustat['sector_name'] = compustat['gsector'].map(gics_map)

# ============================================================
# STEP 5: MERGE S&P 500 MEMBERSHIP WITH COMPUSTAT
# ============================================================

merged = pd.merge(
    sp500[['gvkey']],
    compustat,
    on='gvkey',
    how='inner'
)

print(f"S&P 500 firms with Compustat data: {len(merged)}")

# ============================================================
# STEP 6: FILTER TO TARGET SECTORS AND TOP N BY MARKET CAP
# ============================================================

results = {}

for sector in TARGET_SECTORS:
    sector_df = merged[merged['sector_name'] == sector].copy()
    sector_df = sector_df.dropna(subset=['market_cap_millions'])
    sector_df = sector_df.sort_values('market_cap_millions', ascending=False)
    sector_df = sector_df.head(TOP_N).copy()
    sector_df.loc[:, 'market_cap_billions'] = (sector_df['market_cap_millions'] / 1000).round(2)
    sector_df.loc[:, 'rank'] = range(1, len(sector_df) + 1)
    results[sector] = sector_df
    print(f"\n{'='*60}")
    print(f"SECTOR: {sector} — Top {TOP_N} by Market Cap")
    print(f"{'='*60}")
    print(sector_df[['rank', 'ticker', 'company_name', 'market_cap_billions']].to_string(index=False))

# ============================================================
# STEP 7: EXPORT TO CSV FILES (one per sector)
# ============================================================

for sector, df in results.items():
    filename = f"candidates_{sector.replace(' ', '_')}.csv"
    df[['rank', 'ticker', 'company_name', 'market_cap_billions', 
        'sector_name', 'gsector', 'gvkey']].to_csv(filename, index=False)
    print(f"Saved: {filename}")

# ============================================================
# STEP 8: COMBINED OUTPUT
# ============================================================

all_candidates = pd.concat(results.values(), ignore_index=True)
all_candidates.to_csv("all_sector_candidates.csv", index=False)
print(f"\nCombined file saved: all_sector_candidates.csv")
print(f"Total candidates across all sectors: {len(all_candidates)}")

db.close()

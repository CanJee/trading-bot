"""
Stock universe: large-cap S&P 500 blue chips + high-liquidity tech names.
No ETFs. These are selected for:
  - High liquidity (tight spreads, easy fills)
  - Strong news coverage (better sentiment signal)
  - Mix of sectors to reduce correlation risk
"""

# ── Large-Cap S&P 500 (non-tech) ─────────────────────────────────────────────
SP500_BLUECHIP = [
    "JPM",   # JPMorgan Chase      — Financials
    "BAC",   # Bank of America     — Financials
    "GS",    # Goldman Sachs       — Financials
    "JNJ",   # Johnson & Johnson   — Healthcare
    "UNH",   # UnitedHealth        — Healthcare
    "PFE",   # Pfizer              — Healthcare
    "XOM",   # ExxonMobil          — Energy
    "CVX",   # Chevron             — Energy
    "HD",    # Home Depot          — Consumer Discretionary
    "MCD",   # McDonald's          — Consumer Staples
    "KO",    # Coca-Cola           — Consumer Staples
    "WMT",   # Walmart             — Consumer Staples
    "V",     # Visa                — Financials/Payments
    "MA",    # Mastercard          — Financials/Payments
    "BRK.B", # Berkshire Hathaway  — Conglomerate
]

# ── Large-Cap Tech ────────────────────────────────────────────────────────────
TECH_LARGECAP = [
    "AAPL",  # Apple
    "MSFT",  # Microsoft
    "GOOGL", # Alphabet (Google)
    "AMZN",  # Amazon
    "META",  # Meta Platforms
    "NVDA",  # NVIDIA
    "TSM",   # TSMC (ADR)
    "AVGO",  # Broadcom
    "ORCL",  # Oracle
    "CRM",   # Salesforce
    "ADBE",  # Adobe
    "AMD",   # Advanced Micro Devices
    "INTC",  # Intel
    "QCOM",  # Qualcomm
    "NOW",   # ServiceNow
    "SNOW",  # Snowflake
    "PLTR",  # Palantir
    "NET",   # Cloudflare
]

# ── Combined tradeable universe ───────────────────────────────────────────────
UNIVERSE = SP500_BLUECHIP + TECH_LARGECAP

# Stocks to skip when PDT limit is close (lower volatility, safer to hold)
LOW_VOLATILITY_SUBSET = ["AAPL", "MSFT", "JNJ", "KO", "WMT", "V", "MA", "JPM"]


def get_universe() -> list[str]:
    """Return the full tradeable universe."""
    return list(UNIVERSE)


def get_sector(symbol: str) -> str:
    """Rough sector classification for diversification checks."""
    tech = set(TECH_LARGECAP)
    fin  = {"JPM", "BAC", "GS", "V", "MA", "BRK.B"}
    health = {"JNJ", "UNH", "PFE"}
    energy = {"XOM", "CVX"}
    consumer = {"HD", "MCD", "KO", "WMT"}
    if symbol in tech:    return "Technology"
    if symbol in fin:     return "Financials"
    if symbol in health:  return "Healthcare"
    if symbol in energy:  return "Energy"
    if symbol in consumer: return "Consumer"
    return "Other"

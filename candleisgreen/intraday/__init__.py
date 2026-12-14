"""Continuous trading: strategies checked every tick during US market hours and around the clock for crypto.

Aditi chose continuous trading on 2026-12-06 (DECISIONS D-158). Every order still goes the same way
as a daily one: a proposal in the journal, your approval unless the mode is automatic, the separate
risk service, then the internal simulator. Crypto orders go to the crypto practice account and its own
checks. No intraday model has an evidence tier, so both run in the simulator only.
"""
MOMENTUM = "intraday_momentum"
CRYPTO_TREND = "crypto_trend"
FX_TREND = "fx_trend"
INTRADAY_MODELS = (MOMENTUM, CRYPTO_TREND, FX_TREND)

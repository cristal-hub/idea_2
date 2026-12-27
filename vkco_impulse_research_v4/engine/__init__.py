"""V4 research engine package.

Layers (TZ "VKCO IMPULSE ENTRY RESEARCH V4"):
  features  - per-day causal feature stream: corrected V3 tick stream
              (CorrectedRecorder) + closed-candle indicator/structure series
              + intrabar indicator previews. Nothing uses future data.
  families  - family configs A-F (permission / setup / trigger) and the
              replay engine with the UNIFIED V3 exit mechanics.
  metrics   - trade/daily metrics, MAE/MFE, impulse-delay, exit shares.
  common    - paths, config, day utilities, split definitions.
"""

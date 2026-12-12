"""Event timing rules and sensitivity profiles (no heavy imports: the web app uses this too)."""
PRE, POST, MERGE_GAP, MAX_LEN = 10, 20, 30, 300
CONFIRM_HITS = 3          # matching checks needed before a label counts as confirmed
MIN_SPAN = 0.8            # seconds the matching checks (or movement) must be spread over
STILL_HOLD = 120          # a motionless person or animal keeps an event going this long
# motion: smallest moving area (share of picture); var: pixel-change threshold; see / confirm: AI scores
LEVELS = {"low":    {"motion": 0.006,  "var": 40, "see": 0.45, "confirm": 0.65},
          "medium": {"motion": 0.003,  "var": 28, "see": 0.40, "confirm": 0.55},
          "high":   {"motion": 0.0015, "var": 20, "see": 0.32, "confirm": 0.50}}

"""Decision adapters consume observations and return commands without device handles."""

STRONG_WEIGHT = "distill_run02_abyss_best.pt"
LIFTED_WEIGHT = "lifted.pt"
R4_WEIGHT = "upper-r4-42941376.pt"

# In single-player discovery order. Explicit paths always take precedence.
MODEL_DIRS = {LIFTED_WEIGHT: "lifted", R4_WEIGHT: "r4", STRONG_WEIGHT: "strong"}

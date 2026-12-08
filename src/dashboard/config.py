"""
Central list of every running scenario the dashboard knows about. Add a
new entry here (and nothing else) to make a new profile/scenario show
up on the overview screen -- the layout is built dynamically from this
list at runtime, never hardcoded per-scenario, so Profile 4/5 slot in
the same way later.
"""

SCENARIOS = [
    {
        "scenario": "scenario_1",
        "profile_label": "Profile 1 -- Trend/Momentum",
        "scenario_label": "Scenario 1 (clean start)",
        "vault_subpath": "Profile 1/scenario_1",
    },
    {
        "scenario": "scenario_2",
        "profile_label": "Profile 1 -- Trend/Momentum",
        "scenario_label": "Scenario 2 (real holdings)",
        "vault_subpath": "Profile 1/scenario_2",
    },
    {
        "scenario": "profile2_fresh",
        "profile_label": "Profile 2 -- Warren Buffett",
        "scenario_label": "Fresh start",
        "vault_subpath": "Profile 2 (Buffett)/profile2_fresh",
    },
    {
        "scenario": "profile2_holdings",
        "profile_label": "Profile 2 -- Warren Buffett",
        "scenario_label": "Real holdings",
        "vault_subpath": "Profile 2 (Buffett)/profile2_holdings",
    },
    {
        "scenario": "profile3_fresh",
        "profile_label": "Profile 3 -- Full Quant",
        "scenario_label": "Fresh start",
        "vault_subpath": "Profile 3 (Full Quant)/profile3_fresh",
    },
    {
        "scenario": "profile3_holdings",
        "profile_label": "Profile 3 -- Full Quant",
        "scenario_label": "Real holdings",
        "vault_subpath": "Profile 3 (Full Quant)/profile3_holdings",
    },
]
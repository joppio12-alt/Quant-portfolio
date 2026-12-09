"""
Central list of every running scenario -- the single source of truth for
both the dashboard (dashboard/app.py) and the daily launcher
(run_daily.py). Add a new entry here to make a scenario show up on the
overview screen AND become runnable via run_daily.py -- nothing else
needs to change in either place.
"""

SCENARIOS = [
    {
        "scenario": "scenario_1",
        "profile_key": "profile_1",
        "profile_label": "Profile 1 -- Trend/Momentum",
        "scenario_label": "Scenario 1 (clean start)",
        "vault_subpath": "Profile 1/scenario_1",
        "runner": {"module": "core.daily_runner",
                   "args": ["--profile", "profile_1", "--scenario", "scenario_1"]},
    },
    {
        "scenario": "scenario_2",
        "profile_key": "profile_1",
        "profile_label": "Profile 1 -- Trend/Momentum",
        "scenario_label": "Scenario 2 (real holdings)",
        "vault_subpath": "Profile 1/scenario_2",
        "runner": {"module": "core.daily_runner",
                   "args": ["--profile", "profile_1", "--scenario", "scenario_2"]},
    },
    {
        "scenario": "profile2_fresh",
        "profile_key": "profile_2",
        "profile_label": "Profile 2 -- Warren Buffett",
        "scenario_label": "Fresh start",
        "vault_subpath": "Profile 2 (Buffett)/profile2_fresh",
        "runner": {"module": "profiles.profile_2.runner",
                   "args": ["--scenario", "profile2_fresh"]},
    },
    {
        "scenario": "profile2_holdings",
        "profile_key": "profile_2",
        "profile_label": "Profile 2 -- Warren Buffett",
        "scenario_label": "Real holdings",
        "vault_subpath": "Profile 2 (Buffett)/profile2_holdings",
        "runner": {"module": "profiles.profile_2.runner",
                   "args": ["--scenario", "profile2_holdings"]},
    },
    {
        "scenario": "profile3_fresh",
        "profile_key": "profile_3",
        "profile_label": "Profile 3 -- Full Quant",
        "scenario_label": "Fresh start",
        "vault_subpath": "Profile 3 (Full Quant)/profile3_fresh",
        "runner": {"module": "profiles.profile_3.runner",
                   "args": ["--scenario", "profile3_fresh"]},
    },
    {
        "scenario": "profile3_holdings",
        "profile_key": "profile_3",
        "profile_label": "Profile 3 -- Full Quant",
        "scenario_label": "Real holdings",
        "vault_subpath": "Profile 3 (Full Quant)/profile3_holdings",
        "runner": {"module": "profiles.profile_3.runner",
                   "args": ["--scenario", "profile3_holdings"]},
    },
]
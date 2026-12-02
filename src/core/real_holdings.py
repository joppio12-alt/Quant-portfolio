"""
core/real_holdings.py

Single source of truth for your actual real DEGIRO holdings as of the
last time this was updated -- shared by any seed script that needs to
start a scenario from real-world positions (currently
core/seed_scenario_2.py for Profile 1, core/seed_profile2_holdings.py
for Profile 2). Update this ONE file when your real holdings change;
every seed script that uses it picks up the change automatically.

(ticker, shares, track) -- track drives the DEGIRO fee model
(commission + FX fee for "global", lower flat commission for
"europe"). These reflect economic exposure, not literal listing venue.
"""

REAL_CASH = 488.21

HOLDINGS = [
    ("AKZA.AS", 7, "europe"),
    ("GOOGL", 3, "global"),
    ("AAPL", 7, "global"),
    ("MT.AS", 17, "europe"),
    ("ASM.AS", 2, "europe"),
    ("ASML.AS", 3, "europe"),
    ("BESI.AS", 7, "europe"),
    ("CAT", 2, "global"),
    ("CVX", 3, "global"),
    ("KO", 10, "global"),
    ("CVS", 12, "global"),
    ("DBK.DE", 37, "europe"),
    ("INGA.AS", 75, "europe"),
    ("JNJ", 3, "global"),
    ("AD.AS", 20, "europe"),
    ("KPN.AS", 300, "europe"),
    ("LKFT.AS", 6, "europe"),
    ("MBG.DE", 9, "europe"),
    ("MSFT", 3, "global"),
    ("SHELL.AS", 22, "europe"),
    ("UNA.AS", 10, "europe"),
    ("WHA.AS", 50, "europe"),
]
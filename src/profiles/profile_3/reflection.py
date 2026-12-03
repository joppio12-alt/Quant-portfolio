"""
profiles/profile_3/reflection.py

Bounded sanity-check layer for Profile 3, built on the Obsidian persona
document (claude/trader-profiles/profile-3-full-quant.md, mirrored into
the vault). This is explicitly NOT a decision-making component -- it
never changes any sleeve's holdings, any trade, or any sizing decision.
Its only job is to read the persona doc plus a factual summary of what
sleeves.run_sleeves() just did, and flag anything that looks like it
contradicts something the persona document actually states. Since
Profile 3's trading logic is fully deterministic, this should, when
everything is programmed correctly, almost always come back clean --
that's the point: it's a sanity check against programming/config
mistakes (an exclusion rule silently not applied, a cap quietly
breached, a crash-indicator rule misfiring), not a second opinion on
strategy.

Trigger: maybe_reflect() only calls the LLM when at least one sleeve
rebalanced this cycle (diagnostics[name]["rebalanced"] is True for some
sleeve) -- quiet cycles where nothing changed produce no check and
cost no tokens.

How a flag surfaces: this module never blocks or alters anything by
itself. Whatever it returns is meant to be printed at daily_runner.py's
existing end-of-run commit/discard prompt (per the project's "single
commit gate, no per-trade interruption" design) so a human sees it
before confirming -- wiring that print-out into daily_runner.py is a
Stage 4 task, not done in this module.

Mirrors the persona-loading / Anthropic API-call pattern already used in
profiles/profile_2/strategy.py (load_persona(), MODEL = "claude-sonnet-5"),
kept in its own module since the prompt, persona file, and purpose are
all different from Profile 2's.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from profiles.profile_3.sleeves import SLEEVE_NAMES


# Same hardcoded-path convention as profiles/profile_2/strategy.py's
# PERSONA_PATH -- adjust if your vault location differs.
PERSONA_PATH = Path(
    r"C:\Users\Job\Desktop\Quant-portfolio\TradingVault\Trader Profiles\Profile 3 - Full In-Depth Quant.md"
)

MODEL = "claude-sonnet-5"
MAX_REFLECTION_TOKENS = 500

REFLECTION_LOG_PATH = Path("../data/profile_3_cache/reflections.jsonl")

STATUS_OK = "OK"
STATUS_FLAGGED = "FLAGGED"
STATUS_UNAVAILABLE = "UNAVAILABLE"  # persona missing or API call failed -- never a silent pass


# ---------------------------------------------------------------------
# Persona loading
# ---------------------------------------------------------------------

def load_persona(path=PERSONA_PATH):
    """Reads the Profile 3 Obsidian persona doc as plain text, for use
    as the LLM's system prompt / grounding document. Returns None if the
    file is missing or unreadable -- callers must treat a missing
    persona as "the check can't meaningfully run," not as "nothing to
    flag," since there would be nothing to check consistency against.
    """
    path = Path(path)
    if not path.exists():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


# ---------------------------------------------------------------------
# Cycle summary (the factual material the LLM checks against)
# ---------------------------------------------------------------------

def summarize_cycle(diagnostics, previous_state, updated_state, as_of_date):
    """Builds a plain-text, factual summary of what changed this cycle --
    which sleeves rebalanced, what was added/removed/kept in each, and
    momentum's crash-indicator status if available. This is the material
    handed to the LLM; it contains no LLM output itself, so the check is
    always grounded in what the rules actually did, not a paraphrase.
    """
    lines = [f"Cycle date: {as_of_date}"]

    for name in SLEEVE_NAMES:
        info = diagnostics[name]
        if not info["rebalanced"]:
            continue

        old_holdings = set(previous_state.get(name, {}).get("holdings", {}).keys())
        new_holdings = set(updated_state[name]["holdings"].keys())
        added = sorted(new_holdings - old_holdings)
        removed = sorted(old_holdings - new_holdings)
        kept = sorted(new_holdings & old_holdings)

        lines.append(f"\n{name.upper()} sleeve rebalanced today:")
        lines.append(f"  Added: {', '.join(added) if added else '(none)'}")
        lines.append(f"  Removed: {', '.join(removed) if removed else '(none)'}")
        lines.append(f"  Kept: {', '.join(kept) if kept else '(none)'}")

        if name == "momentum" and info.get("extra"):
            crash_active = info["extra"].get("crash_active")
            beta = info["extra"].get("momentum_beta")
            if crash_active:
                lines.append(
                    f"  Crash indicator ACTIVE this cycle (momentum beta: {beta:.3f}) -- "
                    f"momentum's signal has been sign-flipped per the Dierkes & Krupski rule, "
                    f"meaning this sleeve is now effectively favoring prior losers over prior winners."
                )
            elif beta is not None:
                lines.append(f"  Crash indicator not active (momentum beta: {beta:.3f}).")

    return "\n".join(lines)


# ---------------------------------------------------------------------
# Sanity-check prompt + LLM call
# ---------------------------------------------------------------------

SANITY_CHECK_INSTRUCTIONS = """\
You are reviewing today's portfolio sleeve changes against your own \
documented design and principles (given below as your persona document). \
This system is fully deterministic and rules-based -- every change you \
see was produced by code applying your stated rules, not by judgment. \
Your job is narrow: check whether what happened is consistent with what \
your persona document actually says.

Flag something ONLY if it contradicts a SPECIFIC, EXPLICIT statement in \
your persona document -- for example, holding a name your document says \
to exclude, a sleeve behaving in a way your document says it shouldn't, \
or a stated cap/rule being visibly violated. Do not flag ordinary \
portfolio turnover, a sleeve simply rotating names on its schedule, or \
a judgment call about whether a stock "should" have been picked -- your \
persona document does not make individual stock judgments, so neither \
should you. If you are not looking at a clear, specific contradiction \
with the text of your persona document, the correct answer is that \
nothing is wrong. Do not manufacture concerns to appear thorough -- a \
clean, boring cycle with no flags is the expected and desired outcome \
when the system is working correctly.

Respond in exactly this format:

STATUS: OK
or
STATUS: FLAGGED

(if FLAGGED) one bullet per concern, each naming the specific persona \
statement it contradicts and what you observed instead.

Then, on a new line, a short 2-3 sentence note in your own voice.
"""


def build_sanity_check_prompt(cycle_summary):
    return f"{SANITY_CHECK_INSTRUCTIONS}\n\nToday's sleeve changes:\n\n{cycle_summary}"


def _parse_sanity_check_response(text):
    """Extracts (flagged: bool, concerns: list[str], note: str) from the
    LLM's response. Deliberately conservative: if the STATUS line can't
    be parsed cleanly, this treats it as FLAGGED rather than OK -- a
    malformed response should never silently read as "all clear."
    """
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
        return True, ["Empty response from sanity-check model."], ""

    first_line = lines[0].upper()
    if first_line.startswith("STATUS: OK") or first_line == "STATUS:OK":
        flagged = False
    elif first_line.startswith("STATUS: FLAGGED") or first_line == "STATUS:FLAGGED":
        flagged = True
    else:
        # Unrecognized format -- fail safe to FLAGGED so a human looks at it.
        return True, [f"Could not parse sanity-check response format. Raw response: {text}"], ""

    concerns = []
    note_lines = []
    in_concerns = flagged
    for line in lines[1:]:
        if line.startswith(("-", "*", "•")) and in_concerns:
            concerns.append(line.lstrip("-*• ").strip())
        else:
            in_concerns = False
            note_lines.append(line)

    return flagged, concerns, " ".join(note_lines).strip()


def call_sanity_check_llm(persona_text, cycle_summary, client=None, model=MODEL,
                           max_tokens=MAX_REFLECTION_TOKENS):
    """Calls the Anthropic API to run the sanity check. Returns a dict:
        {"status": "OK"|"FLAGGED"|"UNAVAILABLE", "concerns": [...],
         "note": str, "raw_response": str|None}

    Never raises -- any failure (missing persona, API error) comes back
    as status UNAVAILABLE with an explanatory note, so a reflection
    failure can never break the trading run or silently read as a clean
    pass. UNAVAILABLE should be surfaced at the commit gate the same
    way FLAGGED is -- "the check didn't run" is not the same as
    "the check passed."

    client: an anthropic.Anthropic() instance, or None to construct one
    (mirrors profiles/profile_2/strategy.py's evaluate_ticker convention).
    """
    if persona_text is None:
        return {
            "status": STATUS_UNAVAILABLE,
            "concerns": [],
            "note": "Persona document could not be loaded -- sanity check skipped.",
            "raw_response": None,
        }

    if client is None:
        try:
            import anthropic
            client = anthropic.Anthropic()
        except Exception as e:
            return {
                "status": STATUS_UNAVAILABLE,
                "concerns": [],
                "note": f"Could not initialize Anthropic client: {e}",
                "raw_response": None,
            }

    try:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=persona_text,
            messages=[{"role": "user", "content": build_sanity_check_prompt(cycle_summary)}],
        )
        text_block = next((block for block in response.content if getattr(block, "type", None) == "text"), None)
        if text_block is None:
            raise ValueError("No text block in response content (got only thinking/other block types)")
        raw_text = text_block.text
    except Exception as e:
        return {
            "status": STATUS_UNAVAILABLE,
            "concerns": [],
            "note": f"Sanity-check API call failed: {e}",
            "raw_response": None,
        }

    flagged, concerns, note = _parse_sanity_check_response(raw_text)
    return {
        "status": STATUS_FLAGGED if flagged else STATUS_OK,
        "concerns": concerns,
        "note": note,
        "raw_response": raw_text,
    }


# ---------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------

def write_reflection_log(as_of_date, result, path=REFLECTION_LOG_PATH):
    """Appends one JSON line per sanity check run -- every run, not just
    flagged ones, so there's a complete audit trail of when the check
    ran, when it was skipped (no rebalance), and when it came back
    clean, flagged, or unavailable.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "as_of_date": str(as_of_date),
        "logged_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    with open(path, "a") as f:
        f.write(json.dumps(entry) + "\n")


# ---------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------

def maybe_reflect(diagnostics, previous_state, updated_state, as_of_date,
                   persona_text=None, client=None, persona_path=PERSONA_PATH,
                   log_path=REFLECTION_LOG_PATH):
    """Runs the sanity check if -- and only if -- at least one sleeve
    rebalanced this cycle. Returns the result dict (see
    call_sanity_check_llm's docstring) and logs it, or returns None
    without logging anything if no sleeve rebalanced (nothing to check).

    This is the function daily_runner.py should call once per cycle,
    right after sleeves.run_sleeves(). Its return value should be
    printed at the existing commit/discard prompt when status is
    FLAGGED or UNAVAILABLE -- never used to auto-block or auto-modify
    anything.
    """
    if not any(diagnostics[name]["rebalanced"] for name in SLEEVE_NAMES):
        return None

    if persona_text is None:
        persona_text = load_persona(persona_path)

    cycle_summary = summarize_cycle(diagnostics, previous_state, updated_state, as_of_date)
    result = call_sanity_check_llm(persona_text, cycle_summary, client=client)
    write_reflection_log(as_of_date, result, path=log_path)
    return result


if __name__ == "__main__":
    # Manual smoke test: run against whatever sleeve state currently
    # exists on disk, without going through a full daily_runner cycle.
    from profiles.profile_3.sleeves import load_sleeve_state

    state = load_sleeve_state()
    persona = load_persona()
    print("Persona loaded:" if persona else "Persona NOT found at", PERSONA_PATH)
    print(json.dumps(state, indent=2, default=str))
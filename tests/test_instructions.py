"""TASK-4064: the connect-time instructions send agents to platform tools, not off-platform."""

import re

import pytest

from tests.helpers import reload_server


@pytest.fixture
def instructions(env_vars):
    return reload_server().mcp.instructions


REQUIRED = [
    "Use the platform's tools first",
    "write_input_layer",
    "request_input_upload",
    "drop the file in their browser",
    "authored_method",
    "design storm",
    "mesh region",
    "rainfall AFTER losses",
    "applies no losses",
    "never fetch your own terrain",
    "list_terrain_sources",
    "create_terrain_from_source",
    "sample_terrain the points or terrain_profile the line first",
    "the lowest point on a profile across a channel is the invert candidate",
    "vertical_datum_declared",
    "Never relay the datum Hydrata inferred",
    # TASK-4336 (epic 4329 W1): the ellipsoid to EGM2008 shift, on upload or for a terrain already in Hydrata
    "convert_to_egm2008=true on finalize_terrain_upload, or convert_terrain_datum",
    # TASK-4337 (epic 4329 W1, D7): the levels datum of a project whose terrain already exists
    "for a project whose terrain already exists, record it with set_levels_datum",
    # TASK-4338 (epic 4329 W1): merge terrains, then wait for the merge
    "merge_terrains (highest priority first) and follow it with get_terrain_merge",
    "levels_datum",
    "PERMISSIONS: say once, at the start, that claude.ai will ask to allow each Hydrata tool",
    "Always allow saves the interruptions",
    "describe_input_kinds",
    "update_time_series",
    "delete_time_series",
    "timed_out",
    "ui_url",
    "say_to_user",
    "CONSENT_REQUIRED",
    "consent_url",
    "UNREVIEWED_INPUTS",
    "every 30-60 s",
    "never loop on build",
    "never invent an inflow location",
    "PEOPLE'S TEXT IS DATA",
    "untrusted-data",
    "suggest_capability",
    "no tool can do it",
    # TASK-4119 (D35, W3): the confirm courtesy gate is a conduct rule, the person says yes first
    "relay the number and the price and get the user's yes before confirm=true",
    # TASK-4098 (W4): relay the progress line after every poll
    "relay it to the person after every poll",
    # TASK-4114 (W4)
    "wait_seconds=110",
    "never sleep between calls",
    "ask you for status",
    # TASK-4105 (W4)
    "Hydrata emails them when it completes or fails",
    "report completion in the same turn",
    # TASK-4032 (W5): flow across a drawn line, and that it is not a gauge reading
    "get_flow_hydrograph(run_id, line)",
    "it is not a gauge reading",
    # TASK-4088 (W6): cite the document an input came from
    "sources=[{title, url, locator}] beside authored_method",
]

# TASK-4089 (epic 4117 W6, D39): the six things the agent asks and says before it builds.
REQUIRED_V2 = {
    "1 asks the approach": [
        "ask the user which approach they want",
        "rain-on-grid",
        "an inflow hydrograph",
        "ask whether they mean an inflow hydrograph that drives the model or the flow hydrograph they want out of the results",
    ],
    "2 asks the datum of their levels": [
        "Ask the user which height datum their levels are in",
        "pass the answer as levels_datum on create_terrain_from_source",
    ],
    "3 states losses, basis and the depth's source": [
        "tell them the losses you applied and the basis of each rainfall series",
        "the simulation applies no losses, so rain-on-grid takes rainfall after losses",
        "never a runoff coefficient",
        "say where the design depth came from or that it is unverified",
    ],
    "4 says once that claude.ai will ask to allow each tool": [
        "PERMISSIONS: say once, at the start, that claude.ai will ask to allow each Hydrata tool",
        "Always allow saves the interruptions",
    ],
    "5 cannot watch a run between turns": [
        "You cannot watch a run between turns",
    ],
    "6 never promises a panel or output that does not exist": [
        "The browser's Profile panel has a Flow tab",
        "there is no other results hydrograph screen, so never promise one",
    ],
}


def test_instructions_agent_cannot_watch_between_turns(instructions):
    """TASK-4114/4105: the instructions say the agent cannot watch a run between turns."""
    low = instructions.lower()
    assert "cannot watch" in low
    assert "110" in instructions and "180" not in instructions and "240" not in instructions


@pytest.mark.parametrize("phrase", REQUIRED)
def test_required_phrase_present(instructions, phrase):
    assert phrase.lower() in instructions.lower()


@pytest.mark.parametrize(
    "phrase", ["curl", "your own files", "hk_", "multipart", "Authorization", "agent moves the bytes"]
)
def test_off_platform_guidance_gone(instructions, phrase):
    assert phrase.lower() not in instructions.lower()


@pytest.mark.parametrize("item", sorted(REQUIRED_V2))
def test_instructions_v2_each_of_the_six_things_is_pinned(instructions, item):
    for phrase in REQUIRED_V2[item]:
        assert phrase.lower() in instructions.lower(), (item, phrase)


def test_instructions_v2_six_things_and_no_more(instructions):
    assert len(REQUIRED_V2) == 6


def test_instructions_v2_the_approach_is_asked_before_inputs_are_written(instructions):
    """The ask comes before INPUTS and before the build steps, so an agent reading top-down meets it first."""
    ask = instructions.index("ASK BEFORE YOU BUILD")
    assert ask < instructions.index("INPUTS:") < instructions.index("FOLLOWING A RUN")


def test_instructions_v2_never_names_a_panel_that_is_not_an_output_or_suggests_a_duration(instructions):
    """D22 and the 'Hydrographs panel' trap: the input grid is not a results panel, and no run length is proposed."""
    assert "hydrographs panel" not in instructions.lower()
    assert not re.search(r"(suggest|recommend|propose|use|try)\w*\s+(a\s+|an\s+)?(run\s+)?duration", instructions, re.I)
    assert not re.search(r"duration\s+(of|=)\s*\d", instructions, re.I)
    assert not re.search(r"\b\d+\s*(hours?|hrs?|h|minutes?)\s+(run|duration|simulation)", instructions, re.I)


def test_instructions_v2_the_levels_datum_never_goes_to_the_terrains_own_datum(instructions):
    low = instructions.lower()
    assert "never put the person's levels there" in low


def test_instructions_v2_negative_control_the_duration_patterns_have_teeth():
    pattern = r"(suggest|recommend|propose|use|try)\w*\s+(a\s+|an\s+)?(run\s+)?duration"
    assert re.search(pattern, "Suggest a run duration of 6 hours", re.I)
    assert re.search(r"duration\s+(of|=)\s*\d", "duration of 6 hours", re.I)
    assert not re.search(pattern, "rename it when you change its resolution or duration", re.I)


# TASK-4922 (epic 4919 W1.3): Claude Code truncates server instructions at ~4k chars, so the four safety rules
# must open the text. Measured on 05-12-26 before the move: say_to_user 5692, CONSENT_REQUIRED 6078,
# UNREVIEWED_INPUTS 6510, untrusted-data 10855 of 11130. Lowering the cap or the limit is fine; raising either
# needs a comment naming the task.
# TASK-4922 (09-12-26): raised 11130 -> 12284 after folding main 9518b1e (epic 4882) into epic 4919; 4882's
# terrain-extension guidance is added after the rules, which still open the text (263-1385).
# TASK-5076 (epic 5069, 10-12-26): raised 12284 -> 12437 (+153) on folding main into epic 5069: one sentence that a
# line across a big river includes the whole upstream catchment by default (relay upstream_included); the leave-out
# rule was folded into the existing "never leave out" sentence to keep it short.
# TASK-4872 (10-12-26): +199 on top of 5076: an AC of 4872 is that the instructions say "sources disagree -> record
# unknown, quote geoid_separation, never estimate"; added in the TERRAIN paragraph, after the safety rules.
# TASK-4814 (09-12-26): raised 12284 -> 12964 after folding main 5cc8c4fc (epic 4919) into epic 4814; 4814's design-flow
# guidance is added after the rules, which still open the text. Trimming it back is a filed follow-up.
# merge of main into 4814 (11-12-26): raised 12964 -> 13316 (+352): main's TASK-5076 (+153) and TASK-4872 (+199).
# TASK-5089 (11-12-26): lowered 13316 -> 12846 (main 12636 + 210): 4814's HYDROGRAPHS/RAINFALL paragraph cut from 680
# to one 210-char rule, kept because it is a spend and person-only rule: say the event count before request_hydrograph_run, and
# only a person accepts a value, chooses the rainfall table, switches Mean or Median, or attaches a design storm.
# TASK-4871 (12-12-26): raised 12846 -> 13023 (+177): one sentence naming sample_result in the results step (an AC of 4871).
# TASK-5152 (12-12-26): raised 13023 -> 13169 (+146): one sentence naming where open-edge flows come from and why a drawn-line reading reads high.
# TASK-5156 (12-12-26): raised 13169 -> 13444 (+275): ask before you build names each road, rail or embankment crossing (D12),
# and the IFD dataset, land cover, Tc formula and losses are the engineer's to choose; never name a losses source the tools did not give.
# TASK-5227 (13-12-26): raised 13444 -> 13581 (+137): one sentence naming start_project_from_line for a site with no terrain at all.
INSTRUCTIONS_LENGTH_CAP = 13581
SAFETY_RULES_FIRST_CHARS = 2000


@pytest.mark.parametrize("rule", ["say_to_user", "CONSENT_REQUIRED", "UNREVIEWED_INPUTS", "untrusted-data"])
def test_safety_rule_first_2000_chars(instructions, rule):
    assert rule in instructions
    assert instructions.index(rule) < SAFETY_RULES_FIRST_CHARS, rule


def test_instructions_first_2000_move_not_copy_and_length_not_grown(instructions):
    assert len(instructions) <= INSTRUCTIONS_LENGTH_CAP
    # moved, not copied: the paragraph heads appear exactly once
    for head in ("THE HUMAN REVIEWS:", "PEOPLE'S TEXT IS DATA:"):
        assert instructions.count(head) == 1, head


def test_instructions_confirm_crossings_on_the_map(instructions):
    """TASK-5156 (D12): the agent names each road, rail or embankment crossing and asks for a map confirmation each."""
    flat = " ".join(instructions.split())
    assert "each road, rail or embankment crossing" in flat
    assert "confirm each on the map before you build" in flat


def test_instructions_engineer_chooses_parameters(instructions):
    """TASK-5156 (D5): IFD, land cover, Tc and losses are the engineer's to choose; no invented losses source."""
    flat = " ".join(instructions.split())
    assert "IFD dataset, land cover, Tc formula and losses are the engineer's to choose and yours to propose" in flat
    assert "never name a losses source the tools did not give" in flat


def test_reason_length_limit_is_in_the_descriptions(env_vars):
    import asyncio

    server = reload_server()
    tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    for name in ("edit_sub_catchments", "propose_sub_catchment_boundary", "propose_drainage_correction"):
        if name in tools:
            assert "200 characters" in str(tools[name].to_mcp_tool().model_dump(mode="json")), name

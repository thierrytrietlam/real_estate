"""Published claims that a config file or a constant can contradict, checked without data.

METHODOLOGY.md is corrected by hand against measurements, and this run showed how that goes
wrong: a pass chartered to remove four false numbers wrote two more in the same paragraph,
both resting on "the three feeds loaded" when config/commute.json loads two. The claim and
its source live in different files, so nothing caught it. These assertions need no warehouse
and no GTFS, so they run in CI where the numeric re-derivations cannot.
"""

from __future__ import annotations

import json
import re

from ingestion.common import REPO_ROOT

COUNT_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
# how each configured feed is named in prose, so the doc cannot credit one that is not loaded
FEED_PROSE = {"sncf": "SNCF", "idfm": "Mobilités", "transilien": "Transilien"}


def _loaded_feeds() -> list[str]:
    cfg = json.loads((REPO_ROOT / "config" / "commute.json").read_text(encoding="utf-8"))
    return [f["name"] if isinstance(f, dict) else f for f in cfg["feeds"]]


def _methodology() -> str:
    return (REPO_ROOT / "METHODOLOGY.md").read_text(encoding="utf-8")


def test_the_documented_feed_count_matches_config_commute():
    claimed = re.search(r"over the (\w+) feeds loaded", _methodology())
    assert claimed, "METHODOLOGY.md no longer states the universe its footpath figures cover"
    assert claimed.group(1) == COUNT_WORDS[len(_loaded_feeds())]


def test_no_feed_is_credited_that_the_config_does_not_load():
    """Transilien was credited "for the last mile" while being deliberately excluded, and that
    misconception is what produced a 49x overstatement of the cross-operator link count.
    """
    doc, loaded = _methodology(), _loaded_feeds()
    for name, prose in FEED_PROSE.items():
        if name in loaded:
            continue
        assert not re.search(rf"{prose} and [^.]*for the last mile", doc), (
            f"METHODOLOGY.md credits {name}, which config/commute.json does not load"
        )


def test_the_documented_footpath_radius_matches_the_code():
    from transit.commute import FOOTPATH_RADIUS_M

    claimed = re.search(r"footpaths between stops within (\d+) m", _methodology())
    assert claimed, "METHODOLOGY.md no longer states the footpath radius"
    assert int(claimed.group(1)) == FOOTPATH_RADIUS_M

"""Issue #228 regression: personas of a drained opportunity must be free for a new one."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from hearthcore.opportunities import OpportunityCoordinator

PARTY = [
    ("per_bramblepaw", 1637, "bramblepaw", "tank"),
    ("per_tidecaller", 1639, "tidecaller", "healer"),
    ("per_flintlock", 1638, "flintlock", "damage"),
    ("per_ashwick", 1640, "ashwick", "damage"),
    ("per_korrath", 1660, "korrath", "damage"),
]


def _open_and_accept(coord: OpportunityCoordinator, now: int) -> int:
    opp_id = int(coord.create_opportunity(dungeon_id="deadmines_n", creator_guid=1637, faction="alliance",
                                          guild_id=6, now_ts=now, is_shadow=False)["id"])
    for pid, guid, slug, role in PARTY:
        opp = coord.get_opportunity(opp_id)
        assert coord.express_interest(opportunity_id=opp_id, expected_revision=int(opp["revision"]),
                                      persona_id=pid, character_guid=guid, character_slug=slug, role=role,
                                      reason_code="test", available_until=now + 3600, now_ts=now)
    opp = coord.get_opportunity(opp_id)
    assert coord.reserve_party(opportunity_id=opp_id, expected_revision=int(opp["revision"]), now_ts=now).get("ok")
    for pid, guid, _slug, _role in PARTY:
        opp = coord.get_opportunity(opp_id)
        assert coord.confirm_member(opportunity_id=opp_id, expected_revision=int(opp["revision"]),
                                    persona_id=pid, character_guid=guid, now_ts=now).get("ok")
    return opp_id


class BusyPersonaClosedOpportunityTests(unittest.TestCase):
    def test_personas_free_after_opportunity_drained(self) -> None:
        now = 1_796_400_000
        with tempfile.TemporaryDirectory() as d:
            coord = OpportunityCoordinator(Path(d) / "brain.db")
            first = _open_and_accept(coord, now)
            # The run ended, but its interest rows stay 'accepted' (as they did for opportunity #20).
            conn = sqlite3.connect(coord.path)
            conn.execute("UPDATE opportunities SET state = 'drained' WHERE id = ?", (first,))
            conn.commit()
            conn.close()

            second = int(coord.create_opportunity(dungeon_id="deadmines_n", creator_guid=1637, faction="alliance",
                                                  guild_id=6, now_ts=now + 60, is_shadow=False)["id"])
            for pid, guid, slug, role in PARTY:
                opp = coord.get_opportunity(second)
                self.assertTrue(coord.express_interest(opportunity_id=second, expected_revision=int(opp["revision"]),
                                                       persona_id=pid, character_guid=guid, character_slug=slug,
                                                       role=role, reason_code="test",
                                                       available_until=now + 3600, now_ts=now + 60))
            opp = coord.get_opportunity(second)
            res = coord.reserve_party(opportunity_id=second, expected_revision=int(opp["revision"]), now_ts=now + 60)
            self.assertTrue(res.get("ok"), res)


if __name__ == "__main__":
    unittest.main()

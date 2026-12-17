"""Explicit, fixed topology for the supervised two-lane laboratory."""
DUAL_LANES = {"OBU_1": 1, "OBU_2": 2}


def lane_matches(value, obu_id):
    return type(value) is int and value == DUAL_LANES.get(obu_id)

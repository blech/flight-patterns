import pandas as pd


def test_address_blocks():
    from military import military_address
    assert military_address("ae1234") and military_address("AE5F00")   # the US military block
    assert military_address("43c6f1") and military_address("3f5a10")   # the UK's and Germany's
    assert military_address("c2b001")                                  # Canada's
    assert not military_address("a12345") and not military_address("adf7c7")  # N-numbers end at adf7c7
    assert not military_address("4ca8e1") and not military_address("") and not military_address(None)


def test_callsigns_types_and_addresses():
    from military import is_military
    assert is_military("a00001", "RCH871", "C17")      # Air Mobility Command
    assert is_military("400a1b", "TOW2233", "A332")    # an RAF Voyager on a civil address
    assert is_military("a8c3d1", "RIVET41", "F5")      # a contractor's F-5 on an N-number
    assert is_military("ae0f3c", None, "B752")         # a C-32 with no callsign
    assert not is_military("a12345", "DAL352", "B752") and not is_military("4ca8e1", "RYR12AB", "B738")
    assert not is_military("a12345", None, None)


def test_mask_over_columns():
    from military import military_mask
    f = pd.DataFrame(dict(icao=["ae0001", "a12345", "a12346"], callsign=["SAM44", "UAL1", None],
                          type=["C32", "A320", "C17"]))
    assert list(military_mask(f["icao"], f["callsign"], f["type"])) == [True, False, True]

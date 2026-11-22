import pandas as pd
import pytest

from fixtures import two_region_day


def read(d):
    return pd.read_parquet(d)


def test_two_regions_one_pass(tmp_path):
    from traces_to_parquet import main
    day = two_region_day(tmp_path / "day")
    main([str(day), "-o", f"{tmp_path}/out-{{region}}", "--region", "us", "--region", "europe", "-j", "1"])
    us, eu = read(tmp_path / "out-us"), read(tmp_path / "out-europe")
    assert set(us.icao) == {"a0000a"} and len(us) == 40
    assert set(eu.icao) == {"40000b"} and len(eu) == 40


def test_single_region_unchanged(tmp_path):
    from traces_to_parquet import main
    day = two_region_day(tmp_path / "day")
    main([str(day), "-o", str(tmp_path / "out"), "-j", "1"])  # default region us, plain output folder
    us = read(tmp_path / "out")
    assert set(us.icao) == {"a0000a"} and len(us) == 40
    assert us.callsign.iloc[0] == "TST1" and us.category.iloc[0] == "A3"


def test_several_regions_need_pattern(tmp_path):
    from traces_to_parquet import main
    day = two_region_day(tmp_path / "day")
    with pytest.raises(SystemExit):
        main([str(day), "-o", str(tmp_path / "out"), "--region", "us", "--region", "europe"])

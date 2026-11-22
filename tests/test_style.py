import numpy as np


def rgb(alt, scale):
    from style import alt_colours
    return alt_colours(np.array([alt], dtype=float), scale)[0].astype(int)


def test_fr24_scale_landmarks():
    r, g, b = rgb(1000, "fr24")
    assert r > 200 and g > 200 and b < 120            # yellow near the ground
    r, g, b = rgb(10000, "fr24")
    assert g > 200 and r < 140                        # green-aqua in the stacks
    r, g, b = rgb(38000, "fr24")
    assert b > 200 and r > 100 and g < 80             # purple at cruise


def test_fr24_stack_band_resolves():
    # 1,000 ft apart within a stack should be visibly different colours
    a, b = rgb(8000, "fr24"), rgb(9000, "fr24")
    assert np.abs(a - b).sum() >= 25


def test_orange_blue_ends():
    r, g, b = rgb(1000, "orange_blue")
    assert r > 200 and b < 80
    r, g, b = rgb(30000, "orange_blue")
    assert b > 90 and r < 40


def test_themes_from_t100():
    from style import THEMES
    assert tuple(THEMES["light"]["bg"]) == (255, 255, 255) and tuple(THEMES["light"]["ink"]) == (9, 9, 11)
    assert tuple(THEMES["dark"]["bg"]) == (9, 9, 11) and tuple(THEMES["dark"]["ink"]) == (250, 250, 250)


def test_font_present():
    from style import FONT
    assert FONT.exists() and FONT.name == "B612Mono-Regular.ttf"

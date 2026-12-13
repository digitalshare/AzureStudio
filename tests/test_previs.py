from previs.finish import build_prompt, layout_text


def test_layout_text_describes_staging():
    layout = {"horizon": 0.52, "items": [
        {"label": "white lighthouse", "box": [0.62, 0.25, 0.68, 0.7]},
        {"label": "dark boulder", "box": [0.3, 0.6, 0.38, 0.7]},
        {"label": "dark boulder", "box": [0.5, 0.62, 0.58, 0.72]},
    ]}
    text = layout_text(layout)
    assert "horizon is a level line across the middle" in text
    assert "one white lighthouse, tall in frame, right of centre, from the upper third down to the lower third" in text
    assert "2 separate objects, each a dark boulder, spread in the centre in the lower third" in text
    assert "lighthouse at dusk" in build_prompt({"prompt": "A lighthouse at dusk"}, layout)


def test_layout_text_when_horizon_is_out_of_frame():
    assert "looks upward" in layout_text({"horizon": 1.4, "items": []})
    assert "looks downward" in layout_text({"horizon": -0.2, "items": []})

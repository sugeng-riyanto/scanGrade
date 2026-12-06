import pytest
from app.services.scanmeet_board import render_pdf, validate_strokes

MARK = {"tool": "pen", "color": "#173762", "width": 4, "points": [[0, 0], [24.56, 55.6]]}


@pytest.mark.parametrize("override", [
    {"tool": "javascript"}, {"color": "blue"}, {"width": True}, {"width": 4.0},
    {"points": [[None, 0], [12, 244]]}, {"points": [[0, 0], [float("nan"), 1]]},
    {"points": [[-1, 0], [1001, 561]]}, {"points": [[1, 1]] * 129},
    {"tool": "arrow", "points": [[1, 1]] * 3}, {"tool":"text", "points":[[1,2]], "label":"x\x00"},
])
def test_invalid_tool_geometry_or_payload_rejected(override):
    with pytest.raises(ValueError):
        validate_strokes([{**MARK, **override}])


def test_all_tools_render_as_pdf_and_payload_is_bounded():
    items = [{**MARK, "tool": word} for word in ("pen", "highlight", "line", "arrow", "box", "ellipse")]
    items.append({**MARK, "tool": "text", "points": [[5, 9]], "label": "Catatan pilot <staging>"})
    assert validate_strokes(items)[0]["points"][-1] == [24.6, 55.6]
    assert render_pdf("Papan rapat", items).read().startswith(b"%PDF")
    with pytest.raises(ValueError):
        validate_strokes([MARK] * 181)

"""Bounded whiteboard geometry; no executable or remote content."""
from io import BytesIO
from math import atan2, cos, isfinite, sin, pi
import unicodedata

from app.services import scanmeet_board_bitmap as bitmap

TABLE = "scanmeet_whiteboards"
TOOLS = {"pen", "highlight", "line", "arrow", "box", "ellipse", "text"}
COLORS = {"#173762", "#1766be", "#117867", "#bd3048", "#b65d07", "#743ab8", "#161d2b"}
WIDTHS = {2, 4, 7, 12}
SIZE_LIMIT = 350_000
MAX_STROKES = 180
BOARD_W, BOARD_H = 1000, 560


def _number(value, max_value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return 0 <= value <= max_value and isfinite(value)


def validate_strokes(items):
    if not isinstance(items, list) or len(items) > MAX_STROKES:
        raise ValueError("invalid_board")
    result = []
    images = 0
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid_board")
        if item.get("tool") == "bitmap":
            images += 1
            points = item.get("points")
            if images > bitmap.MAX_IMAGES or not isinstance(points, list) or len(points) != 2 or any(
                not isinstance(p, list) or len(p) != 2 or not _number(p[0], BOARD_W)
                or not _number(p[1], BOARD_H) for p in points
            ):
                raise ValueError("invalid_board")
            (x, y), (a, b) = [[round(p[0], 1), round(p[1], 1)] for p in points]
            if a <= x or b <= y:
                raise ValueError("invalid_board")
            result.append({"tool": "bitmap", "points": [[x,y],[a,b]],
                           "bitmap": bitmap.normalize_bitmap(item.get("bitmap"))})
            continue
        tool, color, width = (item.get(key) for key in ("tool", "color", "width"))
        if not isinstance(tool, str) or not isinstance(color, str) or type(width) is not int:
            raise ValueError("invalid_board")
        if tool not in TOOLS or color not in COLORS or width not in WIDTHS:
            raise ValueError("invalid_board")
        points = item.get("points")
        expected = (1, 1) if tool == "text" else (2, 128) if tool in {"pen", "highlight"} else (2, 2)
        if not isinstance(points, list) or not expected[0] <= len(points) <= expected[1]:
            raise ValueError("invalid_board")
        if any(not isinstance(p, list) or len(p) != 2 or
               not _number(p[0], BOARD_W) or not _number(p[1], BOARD_H) for p in points):
            raise ValueError("invalid_board")
        shape = {"tool": tool, "color": color, "width": width,
                 "points": [[round(p[0], 1), round(p[1], 1)] for p in points]}
        if tool == "text":
            label = item.get("label")
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 120 or any(
                unicodedata.category(c).startswith("C") for c in label
            ):
                raise ValueError("invalid_board")
            shape["label"] = label.strip()
        result.append(shape)
    return result


def render_pdf(title, strokes):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import landscape, A4
    from reportlab.pdfgen.canvas import Canvas

    result = BytesIO()
    width, height = landscape(A4)
    pdf = Canvas(result, pagesize=(width, height))
    pdf.setTitle("ScanMeet - Anotasi")
    pdf.setFont("Helvetica-Bold", 13)
    pdf.setFillColor(HexColor("#173762"))
    pdf.drawString(30, height - 34, "ScanMeet | " + title[:100])
    pdf.saveState()
    pdf.translate(30, 55)
    factor = min((width - 60) / BOARD_W, (height - 110) / BOARD_H)
    pdf.scale(factor, factor)
    clip = pdf.beginPath()
    clip.rect(0, 0, BOARD_W, BOARD_H)
    pdf.clipPath(clip, stroke=0)
    for item in validate_strokes(strokes):
        if item["tool"] == "bitmap":
            (x, y), (a, b) = item["points"]
            pdf.setStrokeAlpha(1)
            pdf.setFillAlpha(1)
            pdf.drawImage(bitmap.pdf_bitmap(item["bitmap"]), x, BOARD_H-b, width=a-x, height=b-y)
            continue
        tool, thickness = item["tool"], item["width"]
        color = HexColor(item["color"])
        pdf.setStrokeColor(color)
        pdf.setFillColor(color)
        pdf.setStrokeAlpha(.28 if tool == "highlight" else 1)
        pdf.setLineWidth(thickness * (3 if tool == "highlight" else 1))
        pdf.setLineCap(1)
        pdf.setLineJoin(1)
        coords = [(x, BOARD_H-y) for x, y in item["points"]]
        x, y = coords[0]
        if tool == "text":
            pdf.setFont("Helvetica", 12 + thickness)
            pdf.drawString(x, y - (12 + thickness), item["label"])
            continue
        a, b = coords[-1]
        if tool == "box":
            pdf.rect(min(x, a), min(y, b), abs(a-x), abs(b-y))
        elif tool == "ellipse":
            pdf.ellipse(min(x, a), min(y, b), max(x, a), max(y, b))
        elif tool in {"pen", "highlight"} and len(coords) == 2 and (x, y) == (a, b):
            pdf.setFillAlpha(.28 if tool == "highlight" else 1)
            pdf.circle(x, y, thickness * (3 if tool == "highlight" else 1) / 2, stroke=0, fill=1)
            pdf.setFillAlpha(1)
        else:
            path = pdf.beginPath()
            path.moveTo(x, y)
            for px, py in coords[1:]:
                path.lineTo(px, py)
            pdf.drawPath(path)
            if tool == "arrow":
                angle = atan2(b-y, a-x)
                length = 10 + 2 * thickness
                for offset in (-pi/7, pi/7):
                    pdf.line(a, b, a - length*cos(angle + offset), b - length*sin(angle + offset))
    pdf.restoreState()
    pdf.showPage()
    pdf.save()
    result.seek(0)
    return result

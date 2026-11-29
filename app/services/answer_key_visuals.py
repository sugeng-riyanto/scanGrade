"""Render bounded LaTeX and declarative charts without executing document content."""
from functools import lru_cache
from io import BytesIO
import json
from math import isfinite
import re
from threading import Lock

from PIL import Image

_BLOCK = re.compile(r"(?ms)^```chart[ \t]*\n(.*?)^```[ \t]*$"
                    r"|(?<!\\)\$\$(.+?)(?<!\\)\$\$"
                    r"|(?<![\\$])\$([^\s$](?:[^$\n]*?))(?<![\\\s])\$")
_CHEMISTRY = re.compile(r"\\ce\{([^{}]+)\}")
_LOCK = Lock()


def _chemistry(match):
    expression = match[1]
    if not re.fullmatch(r"[A-Za-z0-9+() .·<>^\-=]+", expression):
        raise ValueError("Unsupported chemical notation")
    expression = re.sub(r"(?<=[A-Za-z)])(\d+)", r"_{\1}", expression)
    expression = re.sub(r"\^(\d*[+-])", r"^{\1}", expression)
    parts = re.split(r"(<=>|->|<-|\s+\+\s+)", expression)
    operators = {"<=>": r"\rightleftharpoons", "->": r"\rightarrow", "<-": r"\leftarrow"}
    return r"\,".join(operators.get(part, "+" if part.strip() == "+" else
                                    r"\mathrm{" + part.strip().replace(" ", r"\,") + "}")
                      for part in parts if part.strip())


def _chart(source, output):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.ticker import StrMethodFormatter

    spec = json.loads(source)
    if not isinstance(spec, dict):
        raise ValueError("Expected a chart object")
    kind, x, y = spec.get("type", "line"), spec.get("x"), spec.get("y")
    if kind not in ("line", "bar", "scatter"):
        raise ValueError("Unsupported chart type")
    if not isinstance(x, list) or not isinstance(y, list) or not 0 < len(x) == len(y) <= 100:
        raise ValueError("Invalid chart series")

    def number(value):
        return type(value) in (int, float) and isfinite(value) and abs(value) <= 1e15

    if not all(map(number, y)) or not (all(map(number, x)) or
            (kind != "scatter" and all(isinstance(item, str) and 0 < len(item) <= 40 for item in x))):
        raise ValueError("Invalid chart values")
    figure = Figure(figsize=(6.2, 3.3), dpi=140, layout="constrained")
    FigureCanvasAgg(figure)
    axes = figure.subplots()
    if isinstance(x[0], str):
        positions = list(range(len(x)))
        stride = max(1, (len(x) + 7) // 8)
        axes.set_xticks(positions[::stride], x[::stride], rotation=25, ha="right", parse_math=False)
        x = positions
    else:
        axes.xaxis.set_major_formatter(StrMethodFormatter("{x:,.6g}"))
    axes.yaxis.set_major_formatter(StrMethodFormatter("{x:,.6g}"))
    plot = {"line": axes.plot, "bar": axes.bar, "scatter": axes.scatter}[kind]
    plot(x, y, color="#185D83")
    axes.grid(axis="y", alpha=.22)
    axes.set_axisbelow(True)
    for key, setter in (("title", axes.set_title), ("xlabel", axes.set_xlabel),
                        ("ylabel", axes.set_ylabel)):
        setter(str(spec.get(key, ""))[:90], parse_math=False)
    figure.savefig(output, format="png", facecolor="white")


@lru_cache(maxsize=64)
def _render(kind, source):
    from matplotlib.font_manager import FontProperties
    from matplotlib.mathtext import math_to_image

    if len(source) > (8192 if kind == "chart" else 400):
        return None
    try:
        output = BytesIO()
        with _LOCK:
            if kind == "chart":
                _chart(source, output)
            else:
                normalized = _CHEMISTRY.sub(_chemistry, source.strip())
                math_to_image(f"${normalized}$", output, dpi=190, format="png",
                              color="#16283B", prop=FontProperties(size=14, math_fontfamily="stix"))
        with Image.open(output) as image:
            rgba = image.convert("RGBA")
            background = Image.new("RGBA", rgba.size, "white")
            background.alpha_composite(rgba)
            final = BytesIO()
            background.convert("RGB").save(final, "PNG")
        return final.getvalue()
    except (ValueError, TypeError, OverflowError, RecursionError, RuntimeError):
        return None


def blocks(text, *, limit=16):
    """Yield text or a captioned PNG. Leave unsupported syntax readable."""
    # Limit invocations as well as successful images; malformed input costs work too.
    cursor = 0
    for count, match in enumerate(_BLOCK.finditer(text)):
        if count >= limit:
            break
        kind = "chart" if match[1] is not None else "math"
        source = next(group for group in match.groups() if group is not None)
        png = _render(kind, source)
        if png is None:
            continue
        if match.start() > cursor:
            yield text[cursor:match.start()], None
        yield source.strip(), png
        cursor = match.end()
    if cursor < len(text):
        yield text[cursor:], None


def markdown(text, image_url, *, quarto=False):
    def chart_image(match):
        if match[1] is not None and (png := _render("chart", match[1])):
            uri = image_url(png)
            if quarto:
                return f'<img src="{uri}" alt="Grafik" style="max-width:100%;height:auto">'
            return f"![Grafik]({uri})"
        if quarto and match[1] is None and r"\ce{" in match[0]:
            try:
                return _CHEMISTRY.sub(_chemistry, match[0])
            except ValueError:
                pass
        return match[0]

    return _BLOCK.sub(chart_image, text, count=16)

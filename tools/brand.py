"""The logo of 码需知, as SVG files in docs/brand/.

    pip install shapely
    python3 tools/brand.py

Four sheets seen from the angle of the 3D map on the homepage: requirements,
business objects, tables, pages. One requirement leads to one object, and from
there to three pages. The gaps are cut out, not painted, so the logo works on
any background. Small sizes use the sheets without the lines."""

import math
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

OUT = Path(__file__).resolve().parent.parent / "docs" / "brand"
# The colours of the layers in site/templates/style.css, a little stronger in light.
LIGHT = ("#6d59ab", "#c4671a", "#35805a", "#2673a8")
DARK = ("#b7a8e6", "#e6a468", "#86c7a0", "#7fb6de")
TURN, TILT, WIDE, DEEP = -0.4, 0.62, 28, 15


def at(x: float, layer: int, z: float, step: float) -> tuple[float, float]:
    """A point of a layer (x and z from -1 to 1) in the 64 by 64 picture."""
    across, back = x * WIDE, -z * DEEP
    return (32 + across * math.cos(TURN) + back * math.sin(TURN),
            32 + (layer - 1.5) * step + (across * math.sin(TURN) - back * math.cos(TURN)) * math.sin(TILT))


def sheets(lines: bool, gap: float, step: float) -> list[str]:
    shapes = [Polygon([at(x, layer, z, step) for x, z in ((-1, 1), (1, 1), (1, -1), (-1, -1))])
              .buffer(-2.4).buffer(2.4, quad_segs=6) for layer in range(4)]
    cut = Polygon()
    if lines:
        top, middle = at(-0.1, 0, -0.1, step), at(-0.05, 1, 0.62, step)
        ends = [at(x, 3, 0.42, step) for x in (-0.6, 0.02, 0.64)]
        cut = unary_union([LineString([top, middle]).buffer(1.2)]
                          + [LineString([middle, end]).buffer(1.2) for end in ends]
                          + [Point(point).buffer(2.8, quad_segs=10) for point in (top, middle, *ends)])
    paths = []
    for layer, shape in enumerate(shapes):
        if layer:
            shape = shape.difference(unary_union(shapes[:layer]).buffer(gap))
        shape = shape.difference(cut)
        parts = getattr(shape, "geoms", [shape])
        rings = [ring for part in parts if part.area > 1.2 for ring in (part.exterior, *part.interiors)]
        paths.append("".join("M" + "L".join(f"{x:.2f} {y:.2f}" for x, y in ring.simplify(0.02).coords[:-1]) + "Z"
                             for ring in rings))
    return paths


def svg(paths: list[str], colours: tuple, dark: tuple = ()) -> str:
    """With `dark`, the file follows the light or dark setting by itself."""
    style = ("<style>@media (prefers-color-scheme:dark){"
             + "".join(f".s{i}{{fill:{c}}}" for i, c in enumerate(dark)) + "}</style>") if dark else ""
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="码需知">' + style
            + "".join(f'<path class="s{i}" fill="{c}" fill-rule="evenodd" d="{d}"/>'
                      for i, (d, c) in enumerate(zip(paths, colours))) + "</svg>\n")


def main() -> None:
    OUT.mkdir(exist_ok=True)
    full, small = sheets(True, 1.4, 11.4), sheets(False, 1.9, 11.4)
    for name, text in {
        "logo.svg": svg(full, LIGHT), "logo-dark.svg": svg(full, DARK),
        "logo-small.svg": svg(small, LIGHT), "favicon.svg": svg(small, LIGHT, DARK),
    }.items():
        (OUT / name).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()

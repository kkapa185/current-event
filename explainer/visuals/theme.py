"""Visual styles. Each is a family of choices taken from one of the reference channels; the
renderer reads only from the theme, so a new look is a new dict.

* atlas   - RealLifeLore / Wendover: hypsometric terrain, teal shelves over deep-blue ocean,
            a single hot accent (red) for the subject, white labels, black caption boxes.
* dossier - CaspianReport: dark, desaturated terrain, near-black navy sea, coordinate ruler and
            HUD details, red accent, sober serif-free typography.
* flat    - PolyMatter: no terrain, flat bold colours, chunky black label boxes, saturated blue.
* paper   - Vox: cream paper with grain, muted map, highlighter-yellow emphasis, serif quotes.

Palettes never put a water-like blue early: secondary map highlights must not read as sea.
`emph` colours emphasised words drawn directly on the background; `highlighter` is the marker
swept behind dark text (quotes, headlines).
"""

from __future__ import annotations

ACCENTS = {
    "red": (226, 54, 54),
    "yellow": (255, 204, 0),
    "blue": (46, 134, 255),
    "green": (46, 204, 113),
    "orange": (255, 140, 0),
    "purple": (155, 89, 182),
    "white": (255, 255, 255),
    "teal": (26, 188, 156),
    "grey": (150, 155, 160),
}

THEMES: dict[str, dict] = {
    "atlas": {
        "bg": (14, 22, 34), "bg2": (24, 38, 58), "fg": (255, 255, 255), "muted": (170, 184, 200),
        "accent": (226, 54, 54), "accent2": (255, 204, 0), "positive": (46, 204, 113),
        "emph": (255, 204, 0), "highlighter": (255, 204, 0),
        "palette": [(226, 54, 54), (255, 176, 0), (46, 190, 110), (155, 89, 182), (255, 120, 40), (46, 134, 255)],
        "box": (12, 12, 14), "box_fg": (255, 255, 255),
        "font_display": "display", "font_body": "sans", "font_label": "condensed", "font_quote": "sans",
        "caption_case": "upper", "grain": 0.035, "vignette": 0.35, "hud": False, "paper": False,
        "map": {
            "land_source": "hypsometric", "relief": 1.15, "land_saturation": 0.72, "land_brightness": 1.02,
            "ocean_ramp": [(0.0, (8, 28, 60)), (0.35, (16, 58, 108)), (0.62, (28, 100, 146)),
                           (0.82, (60, 150, 170)), (1.0, (112, 188, 196))],
            "border": (255, 255, 255), "border_alpha": 0.55, "border_width": 1.4,
            "dim_others": 0.32, "space": (6, 10, 18), "atmosphere": (110, 180, 255),
            "label_fg": (255, 255, 255), "label_shadow": (0, 0, 0), "graticule": False,
            "highlight_blend": "multiply",
        },
    },
    "dossier": {
        "bg": (12, 14, 18), "bg2": (24, 27, 33), "fg": (236, 236, 232), "muted": (150, 152, 156),
        "accent": (214, 40, 40), "accent2": (240, 180, 40), "positive": (90, 180, 120),
        "emph": (226, 52, 52), "highlighter": (240, 180, 40),
        "palette": [(214, 40, 40), (240, 170, 40), (90, 180, 120), (180, 120, 200), (230, 120, 60), (90, 150, 220)],
        "box": (214, 40, 40), "box_fg": (255, 255, 255),
        "font_display": "condensed", "font_body": "sans", "font_label": "condensed", "font_quote": "sans",
        "caption_case": "upper", "grain": 0.05, "vignette": 0.5, "hud": True, "paper": False,
        "map": {
            "land_source": "flat", "land_color": (122, 116, 104), "relief": 1.35,
            "ocean_ramp": [(0.0, (6, 9, 16)), (0.5, (14, 22, 34)), (0.85, (30, 44, 58)), (1.0, (48, 64, 78))],
            "border": (230, 230, 225), "border_alpha": 0.45, "border_width": 1.1,
            "dim_others": 0.45, "space": (5, 6, 9), "atmosphere": (90, 110, 140),
            "label_fg": (240, 240, 235), "label_shadow": (0, 0, 0), "graticule": True,
            "highlight_blend": "multiply",
        },
    },
    "flat": {
        "bg": (28, 74, 196), "bg2": (20, 56, 160), "fg": (255, 255, 255), "muted": (200, 214, 255),
        "accent": (255, 214, 0), "accent2": (240, 60, 60), "positive": (60, 220, 140),
        "emph": (255, 214, 0), "highlighter": (255, 214, 0),
        "palette": [(255, 214, 0), (240, 60, 60), (255, 255, 255), (60, 220, 140), (255, 140, 40), (150, 110, 255)],
        "box": (0, 0, 0), "box_fg": (255, 255, 255),
        "font_display": "display", "font_body": "sans", "font_label": "condensed", "font_quote": "sans",
        "caption_case": "upper", "grain": 0.0, "vignette": 0.0, "hud": False, "paper": False,
        "map": {
            "land_source": "flat", "land_color": (236, 232, 222), "relief": 0.0,
            "ocean_ramp": [(0.0, (34, 86, 206)), (1.0, (44, 100, 220))],
            "border": (120, 130, 150), "border_alpha": 0.8, "border_width": 1.2,
            "dim_others": 0.0, "space": (20, 52, 150), "atmosphere": (120, 170, 255),
            "label_fg": (20, 20, 24), "label_shadow": None, "graticule": False,
            "highlight_blend": "normal",
        },
    },
    "paper": {
        "bg": (241, 234, 219), "bg2": (228, 219, 200), "fg": (28, 26, 24), "muted": (110, 102, 92),
        "accent": (226, 61, 40), "accent2": (255, 221, 0), "positive": (40, 140, 90),
        "emph": (214, 52, 30), "highlighter": (255, 221, 0),
        "palette": [(226, 61, 40), (230, 165, 30), (40, 140, 90), (120, 80, 150), (200, 110, 40), (40, 90, 160)],
        "box": (28, 26, 24), "box_fg": (250, 246, 236),
        "font_display": "display", "font_body": "sans", "font_label": "condensed", "font_quote": "serif",
        "caption_case": "upper", "grain": 0.06, "vignette": 0.25, "hud": False, "paper": True,
        "map": {
            "land_source": "flat", "land_color": (232, 222, 200), "relief": 0.55,
            "ocean_ramp": [(0.0, (168, 190, 196)), (1.0, (196, 212, 212))],
            "border": (90, 80, 70), "border_alpha": 0.55, "border_width": 1.1,
            "dim_others": 0.0, "space": (225, 216, 198), "atmosphere": (200, 190, 170),
            "label_fg": (28, 26, 24), "label_shadow": None, "graticule": False,
            "highlight_blend": "normal",
        },
    },
}


def get(name: str) -> dict:
    return THEMES.get(name, THEMES["atlas"])


def color(theme: dict, name: str | list | tuple | None, default: str = "accent") -> tuple[int, int, int]:
    """Resolve a colour given by the planner: a theme role ('accent', 'accent2'), a named colour
    ('red'), a palette index ('p2') or an RGB list."""
    if isinstance(name, (list, tuple)) and len(name) == 3:
        return tuple(int(c) for c in name)  # type: ignore[return-value]
    if not name:
        name = default
    name = str(name).lower()
    if name in theme and isinstance(theme[name], tuple):
        return theme[name]
    if name.startswith("p") and name[1:].isdigit():
        pal = theme["palette"]
        return pal[int(name[1:]) % len(pal)]
    if name in ACCENTS:
        return ACCENTS[name]
    return theme.get(default, theme["accent"])

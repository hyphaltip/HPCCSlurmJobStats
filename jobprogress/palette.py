"""Deterministic partition/queue -> color assignment.

Partition names are read from cluster queries (sinfo/squeue), never
hardcoded, so this works on any cluster's queue names. Colors are assigned
in sorted order from a small fixed hue list so the same partition name
gets the same color across runs; a badge always carries its own text
label, so hue collisions past the base set are only a secondary cue, not
the sole identity channel.
"""

# (background, foreground) pairs, chosen so foreground text clears >=4.5:1
# contrast against the background. Fixed order - never reshuffled.
_BASE_SWATCHES = [
    ("#2976d3", "#ffffff"),  # blue
    ("#1baf7a", "#0b0b0b"),  # aqua
    ("#eda100", "#0b0b0b"),  # gold
    ("#4a3aa7", "#ffffff"),  # violet
    ("#e34948", "#0b0b0b"),  # red
    ("#a83e8f", "#ffffff"),  # purple-pink
    ("#008300", "#ffffff"),  # green
]


def _tint(hex_color, t):
    """Blend hex_color toward white by fraction t (0..1)."""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    r = round(r * (1 - t) + 255 * t)
    g = round(g * (1 - t) + 255 * t)
    b = round(b * (1 - t) + 255 * t)
    return "#{:02x}{:02x}{:02x}".format(r, g, b)


def _wcag_contrast(hex_a, hex_b):
    def luminance(hex_color):
        vals = []
        for i in (1, 3, 5):
            c = int(hex_color[i:i + 2], 16) / 255
            c = c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            vals.append(c)
        r, g, b = vals
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    la, lb = luminance(hex_a) + 0.05, luminance(hex_b) + 0.05
    return max(la, lb) / min(la, lb)


def _best_fg(bg):
    """Pick whichever of black/white ink clears WCAG contrast against bg,
    preferring the higher-contrast option."""
    black, white = "#0b0b0b", "#ffffff"
    return black if _wcag_contrast(bg, black) >= _wcag_contrast(bg, white) else white


def assign_partition_colors(names):
    """names: iterable of partition names seen on the cluster (sinfo/squeue).
    Returns {name: {"bg": hex, "fg": hex}}, stable for a given name set:
    sorted alphabetically, then walked through the fixed swatch list,
    tinting lighter on each lap past the base 8 so more partitions than
    swatches still get distinct (if less separated) colors. Text color is
    re-picked per swatch so tinted laps keep readable contrast.
    """
    out = {}
    for i, name in enumerate(sorted(set(names))):
        lap, slot = divmod(i, len(_BASE_SWATCHES))
        bg, fg = _BASE_SWATCHES[slot]
        if lap:
            bg = _tint(bg, min(0.15 * lap, 0.6))
            fg = _best_fg(bg)
        out[name] = {"bg": bg, "fg": fg}
    return out

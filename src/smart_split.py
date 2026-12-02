#!/usr/bin/env python3
"""Split the focused pane along its longer visual side (hyprland dwindle rule)."""

import sys

import config
import herdr
import layouts


def direction_for(rect, cell_aspect=config.DEFAULTS["cell_aspect"],
                  min_width=0, min_height=0, preferred=None):
    """Wider than tall on screen -> split right, otherwise down.

    When min_width or min_height is > 0, checks the smaller side produced by
    a 50/50 split (width // 2 or height // 2). If the preferred direction would
    fall below its floor while the other direction stays above its floor, the
    split flips to the other direction.
    """
    direction = preferred or ("right" if rect["width"] >= rect["height"] * cell_aspect else "down")
    # Alternate direction must first produce at least 1 cell on both sides (size >= 2)
    # before optional min_width/min_height thresholds are considered.
    fits_right = rect["width"] >= 2 and (min_width <= 0 or (rect["width"] // 2) >= min_width)
    fits_down = rect["height"] >= 2 and (min_height <= 0 or (rect["height"] // 2) >= min_height)
    if direction == "right" and not fits_right and fits_down:
        return "down"
    if direction == "down" and not fits_down and fits_right:
        return "right"
    return direction


def main():
    # ponytail: cell_aspect is a knob because fonts and line spacing move the
    # real ratio; preserve_split is off by default
    settings = config.load()
    initial, target_pane = herdr.target_layout()
    tab_id = initial["tab_id"]

    with herdr.tab_lock(tab_id):
        layout = herdr.export(tab_id=tab_id)["layout"]
        if target_pane not in layouts.pane_ids(layout["root"]):
            raise RuntimeError("pane %s is no longer in tab %s" % (target_pane, tab_id))

        preferred = None
        if settings["preserve_split"]:
            parent = layouts.parent_split(layout["root"], target_pane)
            preferred = parent["direction"] if parent else None   # lone pane: fall through

        needs_rect = (preferred is None or settings["min_width"] > 0 or settings["min_height"] > 0)
        if needs_rect:
            panes = herdr.call("pane.layout", pane_id=target_pane)["layout"]["panes"]
            match = next((p for p in panes if p["pane_id"] == target_pane), None)
            if match is None:
                raise RuntimeError("pane %s not found in layout snapshot" % target_pane)
            direction = direction_for(match["rect"],
                                      cell_aspect=settings["cell_aspect"],
                                      min_width=settings["min_width"],
                                      min_height=settings["min_height"],
                                      preferred=preferred)
        else:
            direction = preferred

        pane = herdr.call("pane.get", pane_id=target_pane)["pane"]
        cwd = pane.get("foreground_cwd") or pane.get("cwd")
        # focus=true: hyprland hands the new window the focus, pane.split defaults to false
        params = {"target_pane_id": target_pane, "direction": direction, "focus": True}
        if cwd:
            params["cwd"] = cwd
        herdr.call("pane.split", **params)
    return 0


def check():
    assert direction_for({"width": 280, "height": 69}) == "right"   # full-width tab
    assert direction_for({"width": 140, "height": 69}) == "right"   # visually square, ties go right
    assert direction_for({"width": 137, "height": 69}) == "down"    # just past square
    assert direction_for({"width": 80, "height": 69}) == "down"     # tall column
    assert direction_for({"width": 80, "height": 69}, cell_aspect=1.0) == "right"
    # min_width flips a 90x25 split from right (45 cols) to down (12 rows)
    assert direction_for({"width": 90, "height": 25}, min_width=60, min_height=10) == "down"
    # both sides below floor keeps the preferred direction
    assert direction_for({"width": 90, "height": 18}, min_width=60, min_height=10) == "right"
    # preserve_split preferred direction also respects min_width floor
    assert direction_for({"width": 90, "height": 25}, min_width=60, min_height=10,
                         preferred="right") == "down"
    # never flip into a 1-row/1-col axis that would produce a zero-sized pane
    assert direction_for({"width": 80, "height": 1}, min_width=41, min_height=0) == "right"
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(check() if "--check" in sys.argv else main())

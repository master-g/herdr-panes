#!/usr/bin/env python3
"""Cycle the tab through layout presets (docs/design.md §4.3).

Two paths: when the next preset runs in the same uniform direction the tab
already has, only the split ratios move and no pane is touched. Otherwise the
panes go through a staging tab, which is the only way to change a tab's shape
without killing what runs in it.
"""

import config
import herdr
import layouts
import reshape

PRESET_DIRECTIONS = {
    "columns": "right",
    "rows": "down",
}

PRESETS = {
    "columns": lambda ids: layouts.tiled(ids, "right"),
    "rows": lambda ids: layouts.tiled(ids, "down"),
}


def next_preset(current, order):
    """The preset name after the one the tab is already in; the first one otherwise."""
    for index, name in enumerate(order):
        if layouts.is_uniform(current, PRESET_DIRECTIONS[name]):
            return order[(index + 1) % len(order)]
    return order[0]


def main():
    order = config.load()["cycle"]
    unknown = [name for name in order if name not in PRESETS]
    if unknown:
        raise ValueError("%s: unknown preset(s) in \"cycle\": %s; known: %s"
                         % (config.path(), ", ".join(unknown), ", ".join(sorted(PRESETS))))

    initial, _ = herdr.target_layout()
    tab_id = initial["tab_id"]
    with herdr.tab_lock(tab_id):
        layout = herdr.export(tab_id=tab_id)["layout"]
        root = layout["root"]
        ids = layouts.pane_ids(root)
        if len(ids) < 2:
            return 0

        preset_name = next_preset(root, order)
        direction = PRESET_DIRECTIONS[preset_name]
        if layouts.is_uniform(root, direction):
            target = layouts.balanced(root)
            for path, ratio in layouts.ratio_plan(root, target):
                herdr.set_split_ratio(path=path, ratio=ratio, tab_id=tab_id)
        else:
            reshape.reshape(layout, PRESETS[preset_name](ids))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

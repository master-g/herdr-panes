#!/usr/bin/env python3
"""Cycle the root split's first-branch ratio through preset widths (docs/design.md §4.2).

Adjusting only the root split ratio moves no panes and kills no processes. When
the root splits down rather than right, this cycles the first branch's height
instead, which is the same idea turned 90°.
"""

import config
import herdr
import layouts


def main():
    # ponytail: a knob, not a constant — thirds suit a wide monitor, halves a laptop
    widths = config.load()["master_widths"]
    initial, _ = herdr.target_layout()
    tab_id = initial["tab_id"]
    with herdr.tab_lock(tab_id):
        layout = herdr.export(tab_id=tab_id)["layout"]
        root = layout["root"]
        if layouts.is_pane(root):
            return 0                       # a single pane fills the tab; nothing to size
        herdr.set_split_ratio(path=[], ratio=layouts.next_in_cycle(root["ratio"], widths),
                              tab_id=tab_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

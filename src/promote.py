#!/usr/bin/env python3
"""Swap the focused pane into the master position (docs/design.md §4.2).

Master is the first pane in visual order. pane.swap keeps both processes, both
pane ids and the tab's shape, so this is lossless. Promoting the pane that is
already master demotes it into the stack, the way hyprland's master layout does.
"""

import herdr
import layouts


def main():
    initial, target_pane = herdr.target_layout()
    tab_id = initial["tab_id"]
    with herdr.tab_lock(tab_id):
        layout = herdr.export(tab_id=tab_id)["layout"]
        ids = layouts.pane_ids(layout["root"])
        if len(ids) < 2:
            return 0
        if target_pane not in ids:
            raise RuntimeError("pane %s is no longer in tab %s" % (target_pane, tab_id))
        swap_with = ids[1] if target_pane == ids[0] else ids[0]
        result = herdr.call("pane.swap", source_pane_id=target_pane, target_pane_id=swap_with)["swap"]
        if not result["changed"]:
            raise RuntimeError("pane.swap %s <-> %s refused: %s"
                               % (target_pane, swap_with, result.get("reason", "unknown")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

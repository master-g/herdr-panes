#!/usr/bin/env python3
"""Change a tab's shape without killing what runs in it (docs/design.md §4.3).

Same-tab pane.move is refused and layout.apply kills processes, so the only way
to move a pane within a tab is out to a staging tab and back. Every step here is
reversible, and a failure puts the tab back the way it was before raising when
possible; if rollback itself fails, the staging tab is left open so no running
process is destroyed.
"""

import uuid

import herdr
import layouts

STAGING_LABEL = "panes-staging"


class ReshapeFailed(RuntimeError):
    pass


def _move(pane_id, expected_source_tab=None, **destination):
    # pane.move reports a refusal in the body, not as an error: same_tab when the
    # destination is where the pane already is, zoomed_tab when either end is zoomed.
    result = herdr.call("pane.move", pane_id=pane_id, destination=destination)["move_result"]
    if not result["changed"]:
        raise ReshapeFailed("pane.move %s refused: %s" % (pane_id, result.get("reason", "unknown")))
    if (expected_source_tab is not None
            and "previous_tab_id" in result
            and result["previous_tab_id"] != expected_source_tab):
        raise ReshapeFailed("pane %s moved from unexpected tab %s (expected %s)"
                            % (pane_id, result["previous_tab_id"], expected_source_tab))


def _tab_panes(tab_id):
    return set(layouts.pane_ids(herdr.export(tab_id=tab_id)["layout"]["root"]))


def _park(pane_ids, source_tab_id, staging_id):
    for pane_id in pane_ids:
        if pane_id not in _tab_panes(source_tab_id):
            raise ReshapeFailed("pane %s left source tab %s during reshape"
                                % (pane_id, source_tab_id))
        _move(pane_id, expected_source_tab=source_tab_id,
              type="tab", tab_id=staging_id, split="right")


def _rebuild(target, tab_id, staging_id):
    for pane_id, target_pane_id, direction, ratio in layouts.insert_plan(target):
        if pane_id not in _tab_panes(staging_id):
            raise ReshapeFailed("pane %s left staging tab %s during rebuild"
                                % (pane_id, staging_id))
        if target_pane_id not in _tab_panes(tab_id):
            raise ReshapeFailed("target pane %s is no longer in tab %s during rebuild"
                                % (target_pane_id, tab_id))
        _move(pane_id, expected_source_tab=staging_id,
              type="tab", tab_id=tab_id, split=direction,
              target_pane_id=target_pane_id, ratio=ratio)


def _open_staging(workspace_id, label=STAGING_LABEL):
    # Keeping staging in the source workspace preserves public pane IDs across moves.
    created = herdr.call("tab.create", label=label, focus=False,
                         workspace_id=workspace_id, cwd="/tmp")
    # tab.create hands back a shell of its own, so staging is never empty
    return created["tab"]["tab_id"], created["root_pane"]["pane_id"]


def _find_staging_tab(label, workspace_id):
    """Locate a staging tab created before a reply timeout, for error reporting only."""
    try:
        tabs = herdr.call("tab.list")["tabs"]
    except RuntimeError:
        return None
    for tab in tabs:
        if tab.get("label") == label and tab.get("workspace_id") == workspace_id:
            return tab["tab_id"]
    return None


def _close_staging(staging_id, own_pane):
    try:
        left = layouts.pane_ids(herdr.export(tab_id=staging_id)["layout"]["root"])
    except herdr.HerdrError as exc:
        if exc.code == "layout_not_found":
            return                              # herdr dropped the tab already
        raise
    stranded = [p for p in left if p != own_pane]
    if stranded:
        raise ReshapeFailed("%d pane(s) stranded in staging tab %s: %s — not closing it"
                            % (len(stranded), staging_id, ", ".join(stranded)))
    # Close only the shell we created; herdr drops the staging tab once it is empty,
    # avoiding a TOCTOU race that could kill a user pane with tab.close.
    try:
        herdr.call("pane.close", pane_id=own_pane)
    except herdr.HerdrError as exc:
        if exc.code not in ("pane_not_found", "tab_not_found"):
            raise


def _rollback(tab_id, staging_id, original, anchor, original_ids):
    try:
        here = layouts.pane_ids(herdr.export(tab_id=tab_id)["layout"]["root"])
        if anchor not in here:
            raise ReshapeFailed("anchor %s is no longer in tab %s" % (anchor, tab_id))
        staged = _tab_panes(staging_id)
        original_set = set(original_ids)
        if not (staged & original_set):
            return                              # nothing was moved into staging yet
        missing = original_set - (set(here) | staged)
        if missing:
            raise ReshapeFailed("cannot rebuild original layout: pane(s) %s left scope"
                                % ", ".join(sorted(missing)))
        _park([p for p in here if p != anchor and p in original_set], tab_id, staging_id)
        _rebuild(original, tab_id, staging_id)
    except Exception as exc:
        raise ReshapeFailed("rollback failed (%s); panes may still be in staging tab %s"
                            % (exc, staging_id))


def _validate_target(current, target):
    current_ids = layouts.pane_ids(current)
    target_ids = layouts.pane_ids(target)
    if not current_ids or any(p is None for p in current_ids):
        raise ValueError("current layout contains missing pane ids")
    if not target_ids or any(p is None for p in target_ids):
        raise ValueError("target layout contains missing pane ids")
    if len(set(current_ids)) != len(current_ids):
        raise ValueError("current layout contains duplicate pane ids")
    if len(set(target_ids)) != len(target_ids):
        raise ValueError("target layout contains duplicate pane ids")
    if set(target_ids) != set(current_ids):
        raise ValueError("target panes %r do not match current panes %r"
                         % (sorted(target_ids), sorted(current_ids)))
    anchor = current_ids[0]
    if target_ids[0] != anchor:
        raise ValueError("target would move %s out of the master slot" % anchor)
    return current_ids, anchor


def _active_layout():
    try:
        return herdr.export()["layout"]
    except RuntimeError:
        return None


def _restore_focus_and_zoom(tab_id, original_focus, zoomed, started_on_tab, prior_pane,
                            rollback_failed=False):
    active_now = _active_layout()
    on_target_tab = (active_now is not None and active_now["tab_id"] == tab_id)

    if rollback_failed:
        # Never touch zoom/focus inside a partially rolled-back tab, but if unzooming
        # a background tab pulled foreground focus onto it, give foreground back.
        if not started_on_tab and zoomed and on_target_tab and prior_pane:
            herdr.call("pane.focus", pane_id=prior_pane)
        return

    # Decide which foreground pane should end up active after restoring tab state.
    if started_on_tab:
        return_foreground = (active_now["focused_pane_id"]
                             if (active_now is not None and not on_target_tab) else None)
    elif not zoomed:
        # Unzoomed background reshape never moved foreground onto tab_id; if tab_id
        # is now active, the user intentionally switched to it, so keep them there.
        if on_target_tab:
            return_foreground = None
        else:
            return_foreground = (active_now["focused_pane_id"]
                                 if active_now is not None else prior_pane)
    else:
        user_switched_elsewhere = (
            active_now is not None
            and not on_target_tab
            and active_now["focused_pane_id"] != prior_pane
        )
        return_foreground = active_now["focused_pane_id"] if user_switched_elsewhere else prior_pane

    tab_error = None
    touched_foreground = False
    try:
        if zoomed:
            touched_foreground = True
            herdr.call("pane.zoom", pane_id=zoomed, mode="on")
        elif original_focus:
            try:
                tab_focus = herdr.export(tab_id=tab_id)["layout"].get("focused_pane_id")
            except RuntimeError:
                tab_focus = None
            if tab_focus != original_focus:
                touched_foreground = True
                herdr.call("pane.focus", pane_id=original_focus)
    except Exception as exc:
        tab_error = exc
    finally:
        if return_foreground:
            should_return = touched_foreground or (not started_on_tab and bool(zoomed) and on_target_tab)
            if tab_error is not None:
                after = _active_layout()
                should_return = (after is not None and after["tab_id"] == tab_id)
            if should_return:
                try:
                    herdr.call("pane.focus", pane_id=return_foreground)
                except Exception:
                    if tab_error is None:
                        raise
    if tab_error is not None:
        raise tab_error


def reshape(layout, target):
    """Give the tab `target`'s shape. True when panes moved, False when nothing to do.

    The anchor — the pane in the master slot — is the one pane that never leaves
    the tab, so `target` has to keep it there. Every other pane is parked in a
    staging tab in the same workspace and moved back in insert_plan order.
    """
    tab_id, current = layout["tab_id"], layout["root"]
    current_ids, anchor = _validate_target(current, target)
    if layouts.shape_equal(current, target):
        return False

    with herdr.tab_lock(tab_id):
        active_before = _active_layout()
        started_on_tab = (active_before is not None and active_before["tab_id"] == tab_id)
        prior_pane = active_before["focused_pane_id"] if active_before is not None else None
        original_focus = layout.get("focused_pane_id")
        # a zoomed tab refuses pane.move at either end, so drop zoom and put it back
        zoomed = original_focus if layout.get("zoomed") else None
        staging_label = "%s-%s" % (STAGING_LABEL, uuid.uuid4().hex[:8])
        staging_id = None
        own_pane = None
        rollback_failed = False
        primary_error = None
        try:
            if zoomed:
                herdr.call("pane.zoom", pane_id=zoomed, mode="off")
            staging_id, own_pane = _open_staging(layout["workspace_id"], label=staging_label)
            _park([p for p in current_ids if p != anchor], tab_id, staging_id)
            _rebuild(target, tab_id, staging_id)
        except Exception as exc:
            primary_error = exc
            if staging_id is None:
                orphan_id = _find_staging_tab(staging_label, layout["workspace_id"])
                if orphan_id is not None:
                    # Without a trusted root_pane ID from tab.create we must not close any
                    # pane inside the tab; report its ID so the user can inspect/close it.
                    raise ReshapeFailed("%s (possible leftover staging tab %s — not closing it)"
                                        % (exc, orphan_id))
            else:
                try:
                    _rollback(tab_id, staging_id, current, anchor, current_ids)
                except Exception:
                    rollback_failed = True
                    raise
            raise
        finally:
            cleanup_error = None
            if staging_id is not None and own_pane is not None and not rollback_failed:
                try:
                    _close_staging(staging_id, own_pane)
                except Exception as exc:
                    cleanup_error = exc
            restore_error = None
            try:
                _restore_focus_and_zoom(tab_id, original_focus, zoomed,
                                        started_on_tab, prior_pane,
                                        rollback_failed=rollback_failed)
            except Exception as exc:
                restore_error = exc
            if primary_error is None:
                if cleanup_error is not None:
                    raise cleanup_error
                if restore_error is not None:
                    raise restore_error
        return True

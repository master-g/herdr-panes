#!/usr/bin/env python3
"""User settings, read from the plugin's config dir (docs/design.md §4.5).

JSON rather than the TOML §4.5 first asked for: `tomllib` landed in 3.11 and
macOS still ships 3.9, so TOML would mean either a dependency or a hand-rolled
parser, and §3 rules out both. Environment variables are not an option either —
plugin actions are launched by the herdr server and inherit its environment, so
a user cannot set one.

A missing file means defaults. A broken one raises: silently ignoring settings
somebody wrote is worse than an action that says what is wrong.
"""

import copy
import json
import math
import os

import layouts

VALID_PRESETS = ("columns", "rows")

DEFAULTS = {
    "cell_aspect": 2.0,          # terminal cell height / width, tunes smart-split
    "preserve_split": False,     # inherit the parent split's direction instead
    "min_width": 0,              # minimum split-side width in cells before flipping (0 disables)
    "min_height": 0,             # minimum split-side height in cells before flipping (0 disables)
    "master_widths": [0.333, 0.5, 0.667],
    "cycle": ["columns", "rows"],
}


def path():
    directory = os.environ.get("HERDR_PLUGIN_CONFIG_DIR")
    if not directory:
        xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        directory = os.path.join(xdg, "herdr", "plugins", "config", "herdr-panes")
    return os.path.join(directory, "config.json")


def _reject_constant(token):
    raise ValueError("non-finite number %s is not valid JSON" % token)


def _checked(where, value, default):
    """Coerce `value` to the shape of `default`, or say where it went wrong."""
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise ValueError("%s: expected true or false, got %r" % (where, value))
        return value
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("%s: expected an integer, got %r" % (where, value))
        return value
    if isinstance(default, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("%s: expected a number, got %r" % (where, value))
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("%s: expected a finite number, got %r" % (where, value))
        return result
    if isinstance(default, list):
        if not isinstance(value, list) or not value:
            raise ValueError("%s: expected a non-empty list, got %r" % (where, value))
        return [_checked("%s[%d]" % (where, index), item, default[0])
                for index, item in enumerate(value)]
    if not isinstance(value, str):
        raise ValueError("%s: expected a string, got %r" % (where, value))
    return value


def _validate(config_path, settings):
    if settings["cell_aspect"] <= 0:
        raise ValueError("%s: cell_aspect: expected a number > 0, got %r"
                         % (config_path, settings["cell_aspect"]))
    for key in ("min_width", "min_height"):
        if settings[key] < 0:
            raise ValueError("%s: %s: expected an integer >= 0, got %r"
                             % (config_path, key, settings[key]))

    prev_f32 = None
    prev_raw = None
    for index, width in enumerate(settings["master_widths"]):
        if not (layouts.RATIO_MIN <= width <= layouts.RATIO_MAX):
            raise ValueError("%s: master_widths[%d]: expected a ratio between %s and %s, got %r"
                             % (config_path, index, layouts.RATIO_MIN, layouts.RATIO_MAX, width))
        width_f32 = layouts.ratio_f32(width)
        if prev_f32 is not None and width_f32 <= prev_f32 + layouts.RATIO_EPSILON:
            raise ValueError("%s: master_widths[%d]: must be strictly increasing above %r (at float32 precision), got %r"
                             % (config_path, index, prev_raw, width))
        prev_f32 = width_f32
        prev_raw = width

    seen = set()
    for index, name in enumerate(settings["cycle"]):
        if name not in VALID_PRESETS:
            raise ValueError("%s: cycle[%d]: unknown preset %r; known: %s"
                             % (config_path, index, name, ", ".join(VALID_PRESETS)))
        if name in seen:
            raise ValueError("%s: cycle[%d]: duplicate preset %r" % (config_path, index, name))
        seen.add(name)


def load(config_path=None):
    """Defaults merged with the user's file. Raises ValueError on a bad one."""
    config_path = config_path or path()
    try:
        handle = open(config_path)
    except FileNotFoundError:
        return copy.deepcopy(DEFAULTS)
    try:
        user = json.load(handle, parse_constant=_reject_constant)
    except ValueError as exc:
        raise ValueError("%s is not valid JSON: %s" % (config_path, exc))
    finally:
        handle.close()

    if not isinstance(user, dict):
        raise ValueError("%s: expected an object at the top level" % config_path)
    unknown = sorted(set(user) - set(DEFAULTS))
    if unknown:
        raise ValueError("%s: unknown setting(s) %s; known: %s"
                         % (config_path, ", ".join(unknown), ", ".join(sorted(DEFAULTS))))

    settings = copy.deepcopy(DEFAULTS)
    for key, value in user.items():
        settings[key] = _checked("%s: %s" % (config_path, key), value, DEFAULTS[key])
    _validate(config_path, settings)
    return settings

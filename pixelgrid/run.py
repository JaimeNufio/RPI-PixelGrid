#!/usr/bin/env python3
"""Run one activity directly, for testing. Defaults come from config.json; flags override them for this run.

For the always-on service with the queue and HTTP API, use pixelgrid.manager (see deploy/pixelgrid.service).
Run from the repository root:

    sudo .venv/bin/python -m pixelgrid.run                      # config defaults
    sudo .venv/bin/python -m pixelgrid.run --activity clock --indefinite
    sudo .venv/bin/python -m pixelgrid.run --activity snow-clock         # a preset: snow + clock widget
    sudo .venv/bin/python -m pixelgrid.run --activity snow --widget clock
    sudo .venv/bin/python -m pixelgrid.run --rate 3 --duration 600
    .venv/bin/python -m pixelgrid.run --help                    # every flag, with its config default
"""
import argparse
import socket
import sys

from pixelgrid.config import CONFIG_PATH, load_config
from pixelgrid.activities import ACTIVITIES, configure
from pixelgrid.widgets import WIDGETS


def flag(name):
    return "--" + name.replace("_", "-")


def resolve_activity(config, name):
    """(activity name, preset name or None) for an activity or preset name."""
    preset = config.get("presets", {}).get(name)
    return (preset["activity"], name) if preset else (name, None)


def build_parser(config, activity_name):
    disp = config["display"]
    activity, _ = resolve_activity(config, activity_name)
    activity_cfg = ACTIVITIES[activity].defaults(config)
    choices = sorted(set(ACTIVITIES) | set(config.get("presets", {})))
    run_cfg = config["run"]
    p = argparse.ArgumentParser(description="Run the LED display. Flags override config.json for this run.")
    p.add_argument("--config", default=str(CONFIG_PATH), help="config file (default: config.json in the repo root)")
    p.add_argument("--activity", choices=choices, help=f"activity or preset to show (config: {run_cfg['activity']})")
    p.add_argument("--widget", action="append", choices=sorted(WIDGETS), dest="widgets",
                   help="widget to draw on top (repeatable); replaces a preset's widgets")
    p.add_argument("--no-widgets", action="store_true", help="drop a preset's widgets")

    r = p.add_argument_group("run")
    r.add_argument("--duration", type=float,
                   help=f"seconds to run; 0 = indefinite (config: {run_cfg['duration']})")
    r.add_argument("--indefinite", action="store_true", help="run until Ctrl+C or SIGTERM")

    d = p.add_argument_group("display")
    d.add_argument("--brightness", type=int, help=f"0-100 (config: {disp['brightness']})")
    d.add_argument("--mapping", help=f"adafruit-hat-pwm, adafruit-hat, regular (config: {disp['mapping']})")
    d.add_argument("--slowdown", type=int, help=f"GPIO slowdown, Pi 4 usually 3-5 (config: {disp['slowdown']})")
    d.add_argument("--fps", type=float, help=f"frames per second (config: {disp['fps']})")
    d.add_argument("--show-bad-pixels", action="store_true",
                   help=f"don't black out bad pixels {disp.get('bad_pixels', [])}")

    s = p.add_argument_group(f"{activity} options")
    for name, (typ, help_text) in ACTIVITIES[activity].OPTIONS.items():
        s.add_argument(flag(name), dest=name, type=typ,
                       # argparse treats % as a format code; strftime options are full of them
                       help=f"{help_text} (config: {activity_cfg.get(name, 'unset')})".replace("%", "%%"))
    return p


def resolve_duration(args, run_cfg):
    if args.indefinite:
        return None
    value = args.duration if args.duration is not None else run_cfg.get("duration", "indefinite")
    if value in ("indefinite", None, 0, 0.0):
        return None
    return float(value)


def service_running(config):
    """True if the display service's API is answering, meaning it owns the panel right now."""
    port = int(config.get("manager", {}).get("http_port", 8080))
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # First pass: find the config file and activity, since the activity decides which flags exist.
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", default=str(CONFIG_PATH))
    pre.add_argument("--activity")
    known, _ = pre.parse_known_args(argv)
    config = load_config(known.config)
    configure(config)
    activity_name = known.activity or config["run"]["activity"]
    activity, _ = resolve_activity(config, activity_name)
    if activity not in ACTIVITIES:
        sys.exit(f"unknown activity {activity_name!r}; available: "
                 f"{', '.join(sorted(set(ACTIVITIES) | set(config.get('presets', {}))))}")

    args = build_parser(config, activity_name).parse_args(argv)

    if service_running(config):
        sys.exit("The display service is running and owns the panel. Stop it first:\n"
                 "  sudo systemctl stop pixelgrid\n"
                 "or send it this activity over the API instead (PUT /activity).")

    for key in ("brightness", "mapping", "slowdown", "fps"):
        if getattr(args, key) is not None:
            config["display"][key] = getattr(args, key)
    if args.show_bad_pixels:
        config["display"]["mask_bad_pixels"] = False

    overrides = {name: getattr(args, name) for name in ACTIVITIES[activity].OPTIONS
                 if getattr(args, name) is not None}
    widgets = [] if args.no_widgets else args.widgets  # None = the preset's widgets
    duration = resolve_duration(args, config["run"])

    # Imported here so --help works without touching the hardware library.
    from pixelgrid.display_manager import DisplayManager
    manager = DisplayManager(config)
    try:
        entry = manager.make_entry(activity_name, overrides, widgets=widgets)
    except ValueError as e:
        manager.matrix.Clear()
        sys.exit(f"error: {e}")
    manager.run_once(entry, duration)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Display service: the entry point systemd runs at boot.

Plays the queue (or the rotation when it's empty), serves the HTTP API
(see api.py), and records every play in SQLite (config "manager" -> "db_path").

    sudo .venv/bin/python -m pixelgrid.manager      (from the repository root)
"""
import argparse
import sys

# Exit code meaning "please restart me". Any non-zero exit makes systemd
# (Restart=on-failure in deploy/pixelgrid.service) start a fresh process.
RESTART_EXIT_CODE = 75

from pixelgrid.config import CONFIG_PATH, load_config, resolve


def start_button(manager, cfg):
    """Listen to the hardware button (config manager.button); None if it's off or can't start.
    A missing button never stops the display."""
    if not cfg or cfg.get("enabled", True) is False:
        return None
    from pixelgrid.button import Button

    def on_press(kind):
        action = cfg.get(kind)
        print(f"Button: {kind} press -> {action}", flush=True)
        manager.button_action(action)

    try:
        button = Button(cfg, on_press).start()
    except Exception as e:  # gpiod not installed, pin busy, no such chip...
        print(f"Button: disabled ({type(e).__name__}: {e})", flush=True)
        return None
    print(f"Button: GPIO{button.gpio}, long press = {button.classifier.long_press}s "
          f"(short: {cfg.get('short')}, long: {cfg.get('long')})", flush=True)
    return button


def main():
    p = argparse.ArgumentParser(description="Run the display service (queue, rotation, HTTP API).")
    p.add_argument("--config", default=str(CONFIG_PATH))
    args = p.parse_args()
    config = load_config(args.config)
    mcfg = config.get("manager", {})

    from pixelgrid.api import start_api
    from pixelgrid.display_manager import DisplayManager
    from pixelgrid.store import Store

    store = Store(resolve(mcfg.get("db_path", "data/pixelgrid.db")))
    manager = DisplayManager(config, store)
    try:
        for item in manager.rotation():
            manager.rotation_entry(item)  # fail fast on a bad config instead of mid-rotation
        manager._order.peek()            # ... including a rotation with everything benched
        manager.mode()                   # ... and manager.mode
        for name in manager.transitions():
            manager.make_transition(name)  # ... and the transition pool
        for kind in ("short", "long"):        # ... and the button's actions
            manager.check_button_action((mcfg.get("button") or {}).get(kind))
    except (ValueError, AttributeError) as e:
        manager.matrix.Clear()
        sys.exit(f"config error in manager.rotation / mode / transitions / button: {e}")

    server = start_api(manager, store, mcfg.get("http_host", "0.0.0.0"),
                       int(mcfg.get("http_port", 8080)), mcfg.get("api_token"))
    button = start_button(manager, mcfg.get("button"))
    try:
        manager.run_service()
    finally:
        if button:
            button.stop()
        server.shutdown()
        store.close()
    if manager.restart_requested:
        print(f"Manager: restart requested; exiting with code {RESTART_EXIT_CODE} so systemd restarts us.",
              flush=True)
        sys.exit(RESTART_EXIT_CODE)


if __name__ == "__main__":
    main()

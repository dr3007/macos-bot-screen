"""``computer_use.background_only`` policy, copied verbatim from the add-on's
tools/computer_use/cua_background.py (screen-side use only; agent-side routing is not in Phase 1)."""


def background_only():
    from hermes_cli.config import load_config_readonly
    from hermes_platform.host.facts import os_family
    return os_family() == "darwin" and (load_config_readonly().get("computer_use") or {}).get("background_only") is True

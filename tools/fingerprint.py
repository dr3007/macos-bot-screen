"""Print signature + sha256(inspect.getsource) of the 6 screen seams on the code base on sys.path.

Use it to re-validate seams.SEAMS after a Hermes update, e.g. with the bundled interpreter:
  cd "<agent-payload>/hermes-agent" && "<agent-payload>/tools/python-*/bin/python3" -I -B -c \
    "import sys; sys.path[:0] = ['.', '../venv/lib/python3.14/site-packages']; exec(open('<repo>/tools/fingerprint.py').read())"
Then review the core diff of every drifted seam BEFORE updating CORE_REF and the hashes.
"""
import hashlib
import importlib
import inspect
import json

SEAMS = [
    ("bots.desktop.runtime", "status"),
    ("bots.desktop.runtime", "start"),
    ("bots.desktop.runtime", "stop"),
    ("bots.desktop.runtime", "rfb_socket_path"),
    ("bots.desktop.thumbnail", "thumbnail_data_url"),
    ("hermes_cli.web_routers.display", "_bridge"),
]
out = {}
for mod, attr in SEAMS:
    fn = getattr(importlib.import_module(mod), attr)
    src = inspect.getsource(fn)
    out[f"{mod}:{attr}"] = {
        "params": list(inspect.signature(fn).parameters),
        "sha256": hashlib.sha256(src.encode("utf-8")).hexdigest(),
        "file": inspect.getsourcefile(fn),
    }
print(json.dumps(out, indent=1))

"""live_secrets.py APPLIED: what `kubectl get secrets -o json` would return in the fake cluster.

The fake kubectl calls this. The "cluster" holds every Secret applied so far in
the test case (a later apply of the same name replaces the earlier one, as
server-side apply does), plus the items of the JSON list named by
FAKE_EXTRA_SECRETS, minus the Secret named by FAKE_DROP_SECRET.
"""
import json, os, sys
import yaml

applied = sys.argv[1]
live = {}
files = [f for f in os.listdir(applied) if f.endswith(".stdin")]
for f in sorted(files, key=lambda f: int(f.split(".")[0])):
    obj = yaml.safe_load(open(os.path.join(applied, f), encoding="utf-8"))
    if (
        isinstance(obj, dict)
        and obj.get("kind") == "Secret"
        and obj.get("metadata", {}).get("namespace") == "argocd"
    ):
        live[obj["metadata"]["name"]] = obj
extra = os.environ.get("FAKE_EXTRA_SECRETS")
if extra:
    for obj in json.load(open(extra, encoding="utf-8"))["items"]:
        live[obj["metadata"]["name"]] = obj
live.pop(os.environ.get("FAKE_DROP_SECRET", ""), None)
json.dump({"apiVersion": "v1", "kind": "List", "items": list(live.values())}, sys.stdout)

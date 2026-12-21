"""make_fixtures.py FIX REV LOCK: GitHub API fixtures for the admin tree in FIX/tree.

History modelled:
  PR #2 (author author-bob, approved by author-alice) added platform/namespaces/* in
  branch commit BR and was merged with a merge commit M2.
  PR #3 (author author-alice, approved by reviewer-carol) added argocd/applicationsets/*
  and was squash-merged as REV, the pinned commit.
"""
import hashlib, json, os, sys
FIX, REV, LOCK, MON_REV, MON_LOCK = sys.argv[1:6]
R = "repos/golden-path-teambravo/golden-path-gitops"
H2, BR, M2, H3 = "2" * 40, "b" * 40, "c" * 40, "3" * 40

routes = []

def put(name, obj, *keys):
    path = os.path.join(FIX, name)
    if isinstance(obj, (bytes, str)):
        open(path, "wb").write(obj if isinstance(obj, bytes) else obj.encode())
    else:
        json.dump(obj, open(path, "w"))
    for k in keys:
        routes.append(f"{k}\t{name}")

def pr(n, author, head, merge):
    return {"number": n, "merged_at": "2026-12-12T00:00:00Z", "base": {"ref": "main"},
            "merge_commit_sha": merge, "user": {"login": author}, "head": {"sha": head}}

put("commit.json", {"sha": REV}, f"{R}/commits/{REV}")
put("compare.json", {"status": "ahead"}, f"{R}/compare/{REV}...main")
put("pulls-rev.json", [pr(3, "author-alice", H3, REV)], f"{R}/commits/{REV}/pulls")
put("pulls-br.json", [pr(2, "author-bob", H2, M2)], f"{R}/commits/{BR}/pulls")
put("pr2-commits.json", [{"sha": BR}, {"sha": H2}], f"{R}/pulls/2/commits")
put("pr2-reviews.json", [{"user": {"login": "author-alice"}, "state": "APPROVED", "commit_id": H2}], f"{R}/pulls/2/reviews")
put("reviews.json", [{"user": {"login": "reviewer-carol"}, "state": "APPROVED", "commit_id": H3}], f"{R}/pulls/3/reviews")
lock = []
for d, last, head in (("platform/namespaces", BR, H2), ("argocd/applicationsets", REV, H3)):
    items = []
    for name in sorted(os.listdir(os.path.join(FIX, "tree", d))):
        p = os.path.join(FIX, "tree", d, name)
        key = f"{d}/{name}".replace("/", "-")
        if os.path.isdir(p):
            items.append({"name": name, "path": f"{d}/{name}", "type": "dir", "sha": "0" * 40})
            continue
        data = open(p, "rb").read()
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        items.append({"name": name, "path": f"{d}/{name}", "type": "file", "sha": blob})
        put(f"raw-{key}", data, f"{R}/contents/{d}/{name}?ref={REV}#raw")
        if name.endswith(".yaml"):
            lock.append(f"{blob} {d}/{name}")
            put(f"last-{key}.json", [{"sha": last}], f"{R}/commits?sha={REV}&path={d}/{name}&per_page=1")
            put(f"athead-{key}.json", {"type": "file", "sha": blob}, f"{R}/contents/{d}/{name}?ref={head}")
    put(f"listing-{d.replace('/', '-')}.json", items, f"{R}/contents/{d}?ref={REV}")

# Monitoring GitOps history: independently approved PR #14.
MON_HEAD = "4" * 40
MON_PATH = "platform/monitoring/values.yaml"

mon_data = open(os.path.join(FIX, "tree", MON_PATH), "rb").read()

mon_blob = hashlib.sha1(
    b"blob %d\0" % len(mon_data) + mon_data
).hexdigest()

put("monitoring-commit.json",
    {"sha": MON_REV},
    f"{R}/commits/{MON_REV}")

put("monitoring-compare.json",
    {"status": "ahead"},
    f"{R}/compare/{MON_REV}...main")

put("monitoring-pulls.json",
    [pr(14, "author-monitoring", MON_HEAD, MON_REV)],
    f"{R}/commits/{MON_REV}/pulls")

put("monitoring-reviews.json",
    [{
        "user": {"login": "reviewer-monitoring"},
        "state": "APPROVED",
        "commit_id": MON_HEAD,
    }],
    f"{R}/pulls/14/reviews")

put("monitoring-values.json",
    {"type": "file", "sha": mon_blob},
    f"{R}/contents/{MON_PATH}?ref={MON_REV}")

put("monitoring-values.yaml",
    mon_data,
    f"{R}/contents/{MON_PATH}?ref={MON_REV}#raw")

put("monitoring-last-commit.json",
    [{"sha": MON_REV}],
    f"{R}/commits?sha={MON_REV}&path={MON_PATH}&per_page=1")

put("monitoring-athead.json",
    {"type": "file", "sha": mon_blob},
    f"{R}/contents/{MON_PATH}?ref={MON_HEAD}")

with open(MON_LOCK, "w", newline="\n") as f:
    f.write(f"# test monitoring lock\n{mon_blob} {MON_PATH}\n")

open(os.path.join(FIX, "routes"), "w", newline="\n").write("\n".join(routes) + "\n")
open(LOCK, "w", newline="\n").write("# test lock\n" + "\n".join(lock) + "\n")

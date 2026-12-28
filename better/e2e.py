#!/usr/bin/env python3
"""End-to-end test of cloudreve-better's "Allow uploads" shares, against a real,
empty, throwaway instance. Standard library only.

    python3 better/e2e.py http://127.0.0.1:5299 [--media DIR]

DIR may hold clip.mp4 and pic.jpg to also check thumbnails and media info of files
uploaded through a share (better/run-e2e.sh generates them). Exits 1 on any failure.
Never point it at a real instance: it signs up users and creates files and shares.
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Navigator capability bits (pkg/filemanager/fs/dbfs/navigator.go)
CAP_CREATE, CAP_RENAME, CAP_UPLOAD, CAP_DOWNLOAD, CAP_LIST = 0, 1, 6, 7, 9
CAP_DELETE, CAP_SOFT_DELETE, CAP_SHARE = 14, 16, 18

parser = argparse.ArgumentParser()
parser.add_argument("base")
parser.add_argument("--media")
args = parser.parse_args()
API = args.base.rstrip("/") + "/api/v4"
results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    return bool(cond)


def req(method, path, body=None, token=None, raw=None, ctype="application/json"):
    headers = {"Content-Type": ctype}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        return json.loads(urllib.request.urlopen(r, timeout=60).read())
    except urllib.error.HTTPError as e:
        return {"code": e.code, "msg": e.read()[:300].decode(errors="replace")}


def login(email):
    req("POST", "/user", {"email": email, "password": "pass123456"})
    res = req("POST", "/session/token", {"email": email, "password": "pass123456"})
    return res["data"]["token"]["access_token"]


def ls(uri, token):
    return req("GET", "/file?" + urllib.parse.urlencode({"uri": uri, "page": 0}), token=token)


def names(uri, token):
    res = ls(uri, token)
    return sorted(f["name"] for f in res.get("data", {}).get("files", []))


def caps(listing):
    raw = base64.b64decode(listing["data"]["props"]["capability"])
    return {i for i in range(len(raw) * 8) if raw[i // 8] & (1 << (i % 8))}


def start_upload(uri, token, size, policy):
    return req("PUT", "/file/upload", {"uri": uri, "size": size, "policy_id": policy,
                                       "last_modified": 1700000000000}, token)


def upload(uri, token, data=b"hello", policy=None):
    """Upload data to uri; returns the API code of the first failing step, or 0."""
    s = start_upload(uri, token, len(data), policy)
    if s["code"] != 0:
        return s["code"]
    s = s["data"]
    chunk = s.get("chunk_size") or len(data) or 1
    for i in range(max(1, -(-len(data) // chunk))):
        r = req("POST", f"/file/upload/{s['session_id']}/{i}", token=token,
                raw=data[i * chunk:(i + 1) * chunk], ctype="application/octet-stream")
        if r["code"] != 0:
            return r["code"]
    return 0


def rename(uri, new, token):
    return req("POST", "/file/rename", {"uri": uri, "new_name": new}, token)


def capacity(token):
    return req("GET", "/user/capacity", token=token)["data"]["used"]


def share(uri, token, **opts):
    res = req("PUT", "/share", dict(uri=uri, **opts), token)
    sid = res["data"].rstrip("/").split("/")[-1]
    return sid, f"cloudreve://{sid}@share"


# ---------------------------------------------------------------- setup
run = str(int(time.time()))
owner, friend = login(f"owner{run}@example.com"), login(f"friend{run}@example.com")
MY = "cloudreve://my"
for p in ["Rewind", "Rewind/Deadlock", "Rewind/Deadlock/Deep", "Closed"]:
    req("POST", "/file/create", {"uri": f"{MY}/{p}", "type": "folder"}, owner)
policy = ls(MY, owner)["data"]["storage_policy"]["id"]
for p in ["Rewind/b.txt", "Rewind/taken.txt", "Rewind/Deadlock/a.txt", "Closed/c.txt", "solo.txt"]:
    upload(f"{MY}/{p}", owner, b"owner data", policy)

sid, S = share(f"{MY}/Rewind", owner, allow_upload=True)
cid, C = share(f"{MY}/Closed", owner)
fid, F = share(f"{MY}/solo.txt", owner, allow_upload=True)

# ---------------------------------------------------------------- share settings
mine = {s["id"]: s for s in req("GET", "/share?page_size=50", token=owner)["data"]["shares"]}
check("owner sees allow_upload on the open share", mine[sid].get("allow_upload") is True)
check("allow_upload is off on the closed share", not mine[cid].get("allow_upload"))
check("allow_upload is forced off on a single-file share", not mine[fid].get("allow_upload"))

# ---------------------------------------------------------------- capabilities
for sub in ["", "/Deadlock", "/Deadlock/Deep"]:
    c = caps(ls(S + sub, friend))
    check(f"friend may add and rename in {sub or '/'}", {CAP_CREATE, CAP_UPLOAD, CAP_RENAME} <= c, sorted(c))
    check(f"friend may not delete or share in {sub or '/'}", not c & {CAP_DELETE, CAP_SOFT_DELETE, CAP_SHARE}, sorted(c))
c = caps(ls(C, friend))
check("closed share grants no add or rename", not c & {CAP_CREATE, CAP_UPLOAD, CAP_RENAME}, sorted(c))

# ---------------------------------------------------------------- uploads
spol = ls(S, friend)["data"]["storage_policy"]["id"]
owner_used, friend_used = capacity(owner), capacity(friend)
check("friend uploads into the share's root", upload(f"{S}/f-root.txt", friend, policy=spol) == 0)
check("friend uploads into a subfolder", upload(f"{S}/Deadlock/f-sub.txt", friend, policy=spol) == 0)
check("friend uploads two levels down", upload(f"{S}/Deadlock/Deep/f-deep.txt", friend, policy=spol) == 0)
check("friend uploads into new nested folders (folder drop)",
      upload(f"{S}/Dropped/Inner/f-drop.txt", friend, policy=spol) == 0)
r = req("POST", "/file/create", {"uri": f"{S}/FriendFolder", "type": "folder"}, friend)
check("friend creates a folder", r["code"] == 0, r.get("msg"))
check("owner sees the friend's files", {"f-root.txt", "Dropped", "FriendFolder"} <= set(names(f"{MY}/Rewind", owner))
      and names(f"{MY}/Rewind/Deadlock/Deep", owner) == ["f-deep.txt"])
info = req("GET", "/file/info?" + urllib.parse.urlencode({"uri": f"{MY}/Rewind/f-root.txt"}), token=owner)
check("friend's uploads are owned by the owner", info["code"] == 0 and info["data"].get("owned") is True, info)
check("uploads count against the owner's storage", capacity(owner) > owner_used)
check("friend's own storage is unchanged", capacity(friend) == friend_used)

# ---------------------------------------------------------------- no overwrite
check("friend cannot overwrite an existing file", upload(f"{S}/b.txt", friend, b"evil", spol) != 0)
b = [f for f in ls(f"{MY}/Rewind", owner)["data"]["files"] if f["name"] == "b.txt"][0]
check("the owner's file is untouched", b["size"] == len(b"owner data"))
r = req("POST", "/file/create", {"uri": f"{S}/b.txt", "type": "file", "err_on_conflict": True}, friend)
check("friend cannot replace a file by creating it", r["code"] != 0, r.get("msg"))

# ---------------------------------------------------------------- cancel own upload
s = start_upload(f"{S}/cancelled.txt", friend, 100, spol)
r = req("DELETE", "/file/upload", {"id": s["data"]["session_id"], "uri": f"{S}/cancelled.txt"}, friend) \
    if s["code"] == 0 else s
check("friend cancels their own upload", r["code"] == 0 and "cancelled.txt" not in names(f"{MY}/Rewind", owner), r)

# ---------------------------------------------------------------- rename
r = rename(f"{S}/Deadlock/a.txt", "a-renamed.txt", friend)
check("friend renames the owner's file in a subfolder", r["code"] == 0
      and "a-renamed.txt" in names(f"{MY}/Rewind/Deadlock", owner), r.get("msg"))
r = rename(f"{S}/FriendFolder", "Friend Folder 2", friend)
check("friend renames a folder", r["code"] == 0 and "Friend Folder 2" in names(f"{MY}/Rewind", owner), r.get("msg"))
r = rename(f"{S}/b.txt", "taken.txt", friend)
check("friend cannot rename onto an existing name", r["code"] != 0 and "b.txt" in names(f"{MY}/Rewind", owner))
for bad in ["../escape.txt", "x/y.txt"]:
    check(f"friend cannot rename to {bad!r}", rename(f"{S}/b.txt", bad, friend)["code"] != 0)
for root in [S, S + "/"]:
    check(f"friend cannot rename the shared folder itself ({root[-7:]})",
          rename(root, "Hacked", friend)["code"] != 0 and "Rewind" in names(MY, owner))

# ---------------------------------------------------------------- still forbidden
r = req("DELETE", "/file", {"uris": [f"{S}/b.txt"]}, friend)
check("friend cannot delete the owner's file", r["code"] != 0 and "b.txt" in names(f"{MY}/Rewind", owner))
r = req("DELETE", "/file", {"uris": [f"{S}/f-root.txt"]}, friend)
check("friend cannot delete even their own upload", r["code"] != 0 and "f-root.txt" in names(f"{MY}/Rewind", owner))
r = req("POST", "/file/move", {"uris": [f"{S}/b.txt"], "dst": f"{S}/Deadlock", "copy": False}, friend)
check("friend cannot move", r["code"] != 0 and "b.txt" in names(f"{MY}/Rewind", owner))
check("friend cannot upload into a share with uploads off", upload(f"{C}/x.txt", friend, policy=spol) != 0)
r = req("POST", "/file/create", {"uri": f"{C}/NewFolder", "type": "folder"}, friend)
check("friend cannot create a folder in a share with uploads off", r["code"] != 0)
check("friend cannot rename in a share with uploads off", rename(f"{C}/c.txt", "c2.txt", friend)["code"] != 0
      and names(f"{MY}/Closed", owner) == ["c.txt"])
check("friend cannot upload into a single-file share", upload(f"{F}/x.txt", friend, policy=spol) != 0)
check("anonymous visitor cannot upload", upload(f"{S}/anon.txt", None, policy=spol) != 0)
check("anonymous visitor cannot rename", rename(f"{S}/b.txt", "anon.txt", None)["code"] != 0)
check("nothing anonymous reached the owner", "anon.txt" not in names(f"{MY}/Rewind", owner))

# ---------------------------------------------------------------- storage path variables
# The owner is the instance's first user, hence its admin. better/run-e2e.sh checks
# where these files are on disk.
pol = req("GET", "/admin/policy/1", token=owner)
if check("admin reads the storage policy", pol["code"] == 0, pol):
    rule = pol["data"]["dir_name_rule"]
    pol["data"]["dir_name_rule"] = "owner-vars/{owner_uid}/{owner_path}"
    r = req("PUT", "/admin/policy/1", {"policy": pol["data"]}, owner)
    check("admin sets a storage path with {owner_path}", r["code"] == 0, r)
    check("owner uploads with {owner_path}", upload(f"{MY}/Rewind/Deadlock/Deep/v-owner.txt", owner, policy=policy) == 0)
    check("friend uploads with {owner_path}", upload(f"{S}/Deadlock/Deep/v-friend.txt", friend, policy=spol) == 0)
    check("friend uploads into a new folder with {owner_path}",
          upload(f"{S}/New/Sub/v-new.txt", friend, policy=spol) == 0)
    pol["data"]["dir_name_rule"] = rule
    r = req("PUT", "/admin/policy/1", {"policy": pol["data"]}, owner)
    check("admin restores the storage path", r["code"] == 0, r)

# ---------------------------------------------------------------- thumbnails and media info
if args.media:
    for name in ["clip.mp4", "pic.jpg"]:
        data = open(os.path.join(args.media, name), "rb").read()
        check(f"friend uploads {name} into a subfolder", upload(f"{S}/Deadlock/{name}", friend, data, spol) == 0)
    time.sleep(4)
    for name in ["clip.mp4", "pic.jpg"]:
        t = req("GET", "/file/thumb?" + urllib.parse.urlencode({"uri": f"{S}/Deadlock/{name}"}), token=friend)
        check(f"thumbnail of {name} is generated for the friend", t["code"] == 0, t.get("msg"))
    time.sleep(3)
    info = req("GET", "/file/info?" + urllib.parse.urlencode(
        {"uri": f"{MY}/Rewind/Deadlock/clip.mp4", "extended": "true"}), token=owner)["data"]
    meta = [k for k in (info.get("metadata") or {}) if k.startswith("stream:")]
    check("media info of the friend's video is saved", len(meta) > 0)

print(f"{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)

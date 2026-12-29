#!/usr/bin/env python3
"""End-to-end test of cloudreve-better's "Allow uploads" and "Allow Manage" shares, against a real,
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
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from html import unescape

# Navigator capability bits (pkg/filemanager/fs/dbfs/navigator.go)
CAP_CREATE, CAP_RENAME, CAP_UPLOAD, CAP_DOWNLOAD, CAP_LIST = 0, 1, 6, 7, 9
CAP_METADATA, CAP_DELETE, CAP_SOFT_DELETE, CAP_SHARE = 8, 14, 16, 18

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


def req(method, path, body=None, token=None, raw=None, ctype="application/json", client=None):
    headers = {"Content-Type": ctype}
    if client:
        headers["X-Cr-Client-Id"] = client
    if token:
        headers["Authorization"] = "Bearer " + token
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        return json.loads(urllib.request.urlopen(r, timeout=60).read())
    except urllib.error.HTTPError as e:
        return {"code": e.code, "msg": e.read()[:300].decode(errors="replace")}


def fetch(path, ua="Mozilla/5.0", **headers):
    """GET a page or file outside the API: (status, headers, body). Doesn't follow redirects."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    r = urllib.request.Request(args.base.rstrip("/") + path, headers={"User-Agent": ua, **headers})
    try:
        res = urllib.request.build_opener(NoRedirect).open(r, timeout=60)
        return res.status, res.headers, res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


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


def start_upload(uri, token, size, policy, **opts):
    return req("PUT", "/file/upload", {"uri": uri, "size": size, "policy_id": policy,
                                       "last_modified": 1700000000000, **opts}, token)


def upload(uri, token, data=b"hello", policy=None, **opts):
    """Upload data to uri; returns the API code of the first failing step, or 0."""
    s = start_upload(uri, token, len(data), policy, **opts)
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


def rename(uri, new, token, client=None):
    return req("POST", "/file/rename", {"uri": uri, "new_name": new}, token, client=client)


def move(uris, dst, token, copy=False):
    return req("POST", "/file/move", {"uris": uris, "dst": dst, "copy": copy}, token)


def delete(uris, token, **opts):
    return req("DELETE", "/file", dict(uris=uris, **opts), token)


def trash(token):
    """The user's trash: original path -> trash URI."""
    files = ls("cloudreve://trash", token).get("data", {}).get("files", [])
    return {urllib.parse.unquote(urllib.parse.urlparse(f["metadata"]["sys:restore_uri"]).path): f["path"] for f in files}


def capacity(token):
    return req("GET", "/user/capacity", token=token)["data"]["used"]


def share(uri, token, **opts):
    res = req("PUT", "/share", dict(uri=uri, **opts), token)
    sid = urllib.parse.urlparse(res["data"]).path.split("/")[2]  # /s/<id>[/<password>]
    return sid, f"cloudreve://{sid}@share"


# ---------------------------------------------------------------- setup
run = str(int(time.time()))
owner, friend = login(f"owner{run}@example.com"), login(f"friend{run}@example.com")
MY = "cloudreve://my"
for p in ["Rewind", "Rewind/Deadlock", "Rewind/Deadlock/Deep", "Closed", "Managed", "Managed/Sub", "Managed/Sub/Deep",
          "Managed/Trashed", "Managed2", "Private"]:
    req("POST", "/file/create", {"uri": f"{MY}/{p}", "type": "folder"}, owner)
policy = ls(MY, owner)["data"]["storage_policy"]["id"]
for p in ["Rewind/b.txt", "Rewind/taken.txt", "Rewind/Deadlock/a.txt", "Closed/c.txt", "solo.txt",
          "Managed/m1.txt", "Managed/m2.txt", "Managed/dup.txt", "Managed/Sub/dup.txt", "Managed/Sub/s.txt",
          "Managed/Trashed/t.txt", "Managed2/z.txt", "Private/p.txt"]:
    upload(f"{MY}/{p}", owner, b"owner data", policy)

sid, S = share(f"{MY}/Rewind", owner, allow_upload=True)
cid, C = share(f"{MY}/Closed", owner)
fid, F = share(f"{MY}/solo.txt", owner, allow_upload=True, allow_manage=True)
mid, M = share(f"{MY}/Managed", owner, allow_upload=True, allow_manage=True)
m2id, M2 = share(f"{MY}/Managed2", owner, allow_upload=True, allow_manage=True)
nid, N = share(f"{MY}/Closed", owner, allow_manage=True)

# ---------------------------------------------------------------- share settings
mine = {s["id"]: s for s in req("GET", "/share?page_size=50", token=owner)["data"]["shares"]}
check("owner sees allow_upload on the open share", mine[sid].get("allow_upload") is True)
check("allow_upload is off on the closed share", not mine[cid].get("allow_upload"))
check("allow_upload is forced off on a single-file share", not mine[fid].get("allow_upload"))

check("owner sees allow_manage on the managed share", mine[mid].get("allow_manage") is True)
check("allow_manage is off on the upload-only share", not mine[sid].get("allow_manage"))
check("allow_manage is forced off without uploads", not mine[nid].get("allow_manage"))
check("allow_manage is forced off on a single-file share", not mine[fid].get("allow_manage"))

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

# ---------------------------------------------------------------- move and delete in a managed share
OM = f"{MY}/Managed"
for sub in ["", "/Sub", "/Sub/Deep"]:
    c = caps(ls(M + sub, friend))
    check(f"managed share: friend may add, rename and delete in {sub or '/'}",
          {CAP_CREATE, CAP_UPLOAD, CAP_RENAME, CAP_SOFT_DELETE} <= c, sorted(c))
    check(f"managed share: no permanent delete, no sharing in {sub or '/'}", not c & {CAP_DELETE, CAP_SHARE}, sorted(c))
check("managed share: friend uploads", upload(f"{M}/up.txt", friend, policy=spol) == 0)
r = move([f"{M}/m1.txt", f"{M}/up.txt"], f"{M}/Sub", friend)
check("friend moves two files into a subfolder", r["code"] == 0 and {"m1.txt", "up.txt"} <= set(names(f"{OM}/Sub", owner))
      and not {"m1.txt", "up.txt"} & set(names(OM, owner)), r)
r = move([f"{M}/Sub/m1.txt"], M, friend)
check("friend moves a file back to the share's root", r["code"] == 0 and "m1.txt" in names(OM, owner), r)
r = move([f"{M}/Sub/Deep"], f"{M}/Trashed", friend)
check("friend moves a folder", r["code"] == 0 and "Deep" in names(f"{OM}/Trashed", owner), r)
r = rename(f"{M}/m2.txt", "m2-renamed.txt", friend)
check("friend renames in the managed share", r["code"] == 0 and "m2-renamed.txt" in names(OM, owner), r)

r = move([f"{M}/dup.txt"], f"{M}/Sub", friend)
check("moving never replaces a file of the same name", r["code"] != 0 and "dup.txt" in names(OM, owner)
      and "dup.txt" in names(f"{OM}/Sub", owner))
check("friend cannot move a folder into itself", move([f"{M}/Trashed"], f"{M}/Trashed/Deep", friend)["code"] != 0
      and "Trashed" in names(OM, owner))
check("friend cannot move the shared folder itself", move([M], f"{M}/Sub", friend)["code"] != 0
      and "Managed" in names(MY, owner))
check("friend cannot move out to their own files", move([f"{M}/m1.txt"], MY, friend)["code"] != 0
      and "m1.txt" in names(OM, owner))
check("friend cannot copy out to their own files", move([f"{M}/m1.txt"], MY, friend, copy=True)["code"] != 0
      and "m1.txt" not in names(MY, friend))
check("friend cannot copy within the share", move([f"{M}/m1.txt"], f"{M}/Sub", friend, copy=True)["code"] != 0
      and "m1.txt" not in names(f"{OM}/Sub", owner))
check("friend cannot move to another managed share", move([f"{M}/m1.txt"], M2, friend)["code"] != 0
      and "m1.txt" in names(OM, owner) and names(f"{MY}/Managed2", owner) == ["z.txt"])
check("friend cannot move from an upload-only share", move([f"{S}/b.txt"], M, friend)["code"] != 0
      and "b.txt" in names(f"{MY}/Rewind", owner))
upload(f"{MY}/mine.txt", friend, policy=ls(MY, friend)["data"]["storage_policy"]["id"])
check("friend cannot move their own file into the share", move([f"{MY}/mine.txt"], M, friend)["code"] != 0
      and "mine.txt" in names(MY, friend))
for esc in [f"{M}/../Private", f"{M}/Sub/../../Private", f"{M}/%2e%2e/Private"]:
    check(f"friend cannot reach outside the share ({esc[len(M):]})", move([f"{M}/m1.txt"], esc, friend)["code"] != 0
          and delete([f"{esc}/p.txt"], friend)["code"] != 0 and names(f"{MY}/Private", owner) == ["p.txt"]
          and "m1.txt" in names(OM, owner))

r = delete([f"{M}/m1.txt"], friend, skip_soft_delete=True)
check("friend cannot delete permanently", r["code"] != 0 and "m1.txt" in names(OM, owner), r)
check("friend cannot delete the shared folder itself", delete([M], friend)["code"] != 0 and "Managed" in names(MY, owner))
check("anonymous visitor cannot delete", delete([f"{M}/m1.txt"], None)["code"] != 0 and "m1.txt" in names(OM, owner))
check("anonymous visitor cannot move", move([f"{M}/m1.txt"], f"{M}/Sub", None)["code"] != 0 and "m1.txt" in names(OM, owner))
check("manage without uploads grants nothing", delete([f"{N}/c.txt"], friend)["code"] != 0
      and rename(f"{N}/c.txt", "n.txt", friend)["code"] != 0 and names(f"{MY}/Closed", owner) == ["c.txt"])
check("nothing can be deleted through a single-file share", delete([f"{F}/solo.txt"], friend)["code"] != 0
      and "solo.txt" in names(MY, owner))

r = delete([f"{M}/m1.txt", f"{M}/Trashed", f"{M}/Sub/up.txt"], friend)
check("friend deletes files and a folder", r["code"] == 0 and not {"m1.txt", "Trashed"} & set(names(OM, owner))
      and "up.txt" not in names(f"{OM}/Sub", owner), r)
bin_ = trash(owner)
check("they are in the owner's trash", {"/Managed/m1.txt", "/Managed/Trashed", "/Managed/Sub/up.txt"} <= set(bin_), bin_)
check("the friend's own trash stays empty", trash(friend) == {})
theirs = [bin_[p] for p in ("/Managed/m1.txt", "/Managed/Trashed") if p in bin_]
check("friend cannot empty the owner's trash", delete(theirs, friend, skip_soft_delete=True)["code"] != 0
      and req("POST", "/file/restore", {"uris": theirs}, friend)["code"] != 0 and trash(owner) == bin_)
r = req("POST", "/file/restore", {"uris": theirs}, owner)
check("owner restores them where they were", r["code"] == 0 and {"m1.txt", "Trashed"} <= set(names(OM, owner))
      and names(f"{OM}/Trashed", owner) == ["Deep", "t.txt"], r)

# Turning it off takes effect on the next request, uploads stay on.
req("POST", f"/share/{mid}", {"uri": OM, "allow_upload": True}, owner)
check("turned off: friend can no longer delete", delete([f"{M}/m1.txt"], friend)["code"] != 0 and "m1.txt" in names(OM, owner))
check("turned off: friend can no longer move", move([f"{M}/m1.txt"], f"{M}/Sub", friend)["code"] != 0
      and "m1.txt" in names(OM, owner))
check("turned off: friend can still upload", upload(f"{M}/later.txt", friend, policy=spol) == 0)

# ---------------------------------------------------------------- who deleted, who uploaded
def file_info(uri, token):
    return req("GET", "/file/info?" + urllib.parse.urlencode({"uri": uri, "extended": "true"}), token=token)["data"]


me = {t: req("GET", "/user/me", token=t)["data"]["id"] for t in (owner, friend)}
req("POST", f"/share/{mid}", {"uri": OM, "allow_upload": True, "allow_manage": True}, owner)
upload(f"{M}/by-friend.txt", friend, policy=spol)
upload(f"{OM}/by-owner.txt", owner, policy=policy)
for name, who in (("by-friend.txt", friend), ("by-owner.txt", owner)):
    f = file_info(f"{OM}/{name}", owner)
    e = [e for e in f["extended_info"]["entities"] if e["id"] == f["primary_entity"]]
    check(f"owner sees who uploaded {name}", e and e[0].get("created_by", {}).get("id") == me[who], f)
delete([f"{M}/by-friend.txt"], friend)
delete([f"{OM}/by-owner.txt"], owner)
meta = {urllib.parse.unquote(urllib.parse.urlparse(f["metadata"]["sys:restore_uri"]).path): f["metadata"]
        for f in ls("cloudreve://trash", owner)["data"]["files"]}
check("the trash tells the friend deleted it", meta["/Managed/by-friend.txt"].get("sys:deleted_by") == me[friend], meta)
check("the trash tells the owner deleted it", meta["/Managed/by-owner.txt"].get("sys:deleted_by") == me[owner], meta)
req("POST", "/file/restore", {"uris": [trash(owner)["/Managed/by-friend.txt"]]}, owner)
f = file_info(f"{OM}/by-friend.txt", owner)
check("a restored file no longer says who deleted it", not [k for k in f.get("metadata") or {} if k.startswith("sys:")], f)
r = req("PATCH", "/file/metadata", {"uris": [f"{OM}/by-friend.txt"],
                                    "patches": [{"key": "sys:deleted_by", "value": me[friend]}]}, owner)
check("nobody can write who deleted a file", r["code"] != 0, r)

# ---------------------------------------------------------------- Cloudreve Desktop
# Its access token must be announced to expire well before it does, so that it refreshes in time.
login_token = req("POST", "/session/token", {"email": f"owner{run}@example.com", "password": "pass123456"})["data"]["token"]
claims = login_token["access_token"].split(".")[1]
real = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["exp"]
said = datetime.fromisoformat(re.sub(r"\.\d+", "", login_token["access_expires"]).replace("Z", "+00:00")).timestamp()
check("an access token still works 5 minutes after its announced expiry", 295 <= real - said <= 305, real - said)

# It replaces a file only if it knows its latest version, but may fill one that was created empty.
D = f"{MY}/Desktop"
req("POST", "/file/create", {"uri": D, "type": "folder"}, owner)
upload(f"{D}/old.mp4", owner, b"old clip", policy)
stale = file_info(f"{D}/old.mp4", owner)["primary_entity"]
req("POST", "/file/create", {"uri": f"{D}/clip.mp4.part", "type": "file"}, owner)
rename(f"{D}/clip.mp4.part", "clip.mp4", owner)
version = dict(entity_type="version", previous=stale)
check("a file created empty accepts its content", upload(f"{D}/clip.mp4", owner, b"whole clip", policy, **version) == 0
      and file_info(f"{D}/clip.mp4", owner)["size"] == 10)
check("a file with content still refuses an outdated version", upload(f"{D}/clip.mp4", owner, b"other", policy, **version) == 40076
      and file_info(f"{D}/clip.mp4", owner)["size"] == 10)
version["previous"] = file_info(f"{D}/clip.mp4", owner)["primary_entity"]
check("and accepts an up-to-date one", upload(f"{D}/clip.mp4", owner, b"newer", policy, **version) == 0
      and file_info(f"{D}/clip.mp4", owner)["size"] == 5)

# ---------------------------------------------------------------- chosen users, tags
third = login(f"third{run}@example.com")
third_id = req("GET", "/user/me", token=third)["data"]["id"]
for p in ["Chosen", "Tagged"]:
    req("POST", "/file/create", {"uri": f"{MY}/{p}", "type": "folder"}, owner)
OC, OT = f"{MY}/Chosen", f"{MY}/Tagged"
for p in ["Chosen/a.txt", "Chosen/b.txt", "Tagged/a.txt", "Tagged/b.txt"]:
    upload(f"{MY}/{p}", owner, b"owner data", policy)
every = dict(allow_upload=True, allow_manage=True, allow_tags=True)


def tag(uris, token, *keys, value="#ff0000", **opts):
    return req("PATCH", "/file/metadata", {"uris": uris, "patches": [dict(key=k, value=value, **opts) for k in keys]}, token)


def tags(uri, token):
    return sorted(k[4:] for k in (file_info(uri, token).get("metadata") or {}) if k.startswith("tag:"))


xid, X = share(OC, owner, limit_users=True, allowed_users=[me[friend]], **every)
mine = {s["id"]: s for s in req("GET", "/share?page_size=50", token=owner)["data"]["shares"]}
check("owner sees the chosen users", mine[xid].get("limit_users") is True and mine[xid].get("allowed_users") == [me[friend]], mine[xid])
seen = req("GET", f"/share/info/{xid}", token=friend)["data"]
check("visitors don't see the list", "allowed_users" not in seen and "limit_users" not in seen, seen)
check("chosen friend may do everything", {CAP_UPLOAD, CAP_SOFT_DELETE, CAP_METADATA} <= caps(ls(X, friend))
      and upload(f"{X}/f.txt", friend, policy=spol) == 0 and tag([f"{X}/f.txt"], friend, "tag:ok")["code"] == 0
      and move([f"{X}/f.txt"], X, friend) is not None and delete([f"{X}/f.txt"], friend)["code"] == 0)


def only_reads(token, who):
    listing = ls(X, token)
    check(f"{who} can still look", listing["code"] == 0 and "a.txt" in names(X, token), listing.get("msg"))
    check(f"{who} gets no other right", not caps(listing) & {CAP_CREATE, CAP_UPLOAD, CAP_RENAME, CAP_SOFT_DELETE, CAP_METADATA})
    before = names(OC, owner)
    codes = [upload(f"{X}/no.txt", token, policy=spol), rename(f"{X}/a.txt", "no.txt", token)["code"],
             delete([f"{X}/a.txt"], token)["code"], tag([f"{X}/a.txt"], token, "tag:no")["code"],
             req("POST", "/file/create", {"uri": f"{X}/no", "type": "folder"}, token)["code"]]
    check(f"{who} can't upload, rename, delete, tag or add folders", 0 not in codes and names(OC, owner) == before
          and tags(f"{OC}/a.txt", owner) == [], codes)


only_reads(third, "a user who wasn't chosen")
only_reads(None, "an anonymous visitor")
req("POST", f"/share/{xid}", {"uri": OC, "limit_users": True, "allowed_users": [], **every}, owner)
only_reads(friend, "with an empty list, a removed friend")
r = req("PUT", "/share", {"uri": OC, "limit_users": True, "allowed_users": ["nope"], **every}, owner)
check("an unknown user is refused", r["code"] != 0, r)
req("POST", f"/share/{xid}", {"uri": OC, "allowed_users": [me[friend]], **every}, owner)
check("limit off: everyone with an account again", upload(f"{X}/t.txt", third, policy=spol) == 0)

tid, G = share(OT, owner, allow_tags=True)
c = caps(ls(G, friend))
check("tags-only share: tags, nothing else", CAP_METADATA in c and not c & {CAP_CREATE, CAP_UPLOAD, CAP_RENAME, CAP_SOFT_DELETE}
      and upload(f"{G}/no.txt", friend, policy=spol) != 0 and rename(f"{G}/a.txt", "no.txt", friend)["code"] != 0, sorted(c))
r = tag([f"{G}/a.txt", f"{G}/b.txt"], friend, "tag:Ace", "tag:Été 1v4")
check("friend tags two files", r["code"] == 0 and tags(f"{OT}/a.txt", owner) == tags(f"{OT}/b.txt", owner) == ["Ace", "Été 1v4"], r)
r = req("PATCH", "/file/metadata", {"uris": [f"{G}/a.txt"], "patches": [{"key": "tag:Ace", "remove": True}]}, friend)
check("friend removes a tag", r["code"] == 0 and tags(f"{OT}/a.txt", owner) == ["Été 1v4"], r)
before = file_info(f"{OT}/a.txt", owner).get("metadata")
for key, value in [("customize:emoji", "😀"), ("customize:icon_color", "#ff0000"), ("thumb:disabled", ""), ("props:description", "x"),
                   ("props:rating", "3"), ("sys:shared_redirect", S), ("sys:shared_owner", me[friend]), ("sys:deleted_by", me[friend]),
                   ("sys:restore_uri", MY), ("dav:x", "x"), ("tag:", "#ff0000"), ("tag:" + "x" * 200, "")]:
    r = [tag([f"{G}/a.txt"], friend, key, value=value)["code"], tag([f"{G}/a.txt"], friend, "tag:ok", key, value=value)["code"],
         req("PATCH", "/file/metadata", {"uris": [f"{G}/a.txt"], "patches": [{"key": key, "remove": True}]}, friend)["code"]]
    check(f"friend can't change {key[:20]}", 0 not in r and file_info(f"{OT}/a.txt", owner).get("metadata") == before, r)
r = tag([G], friend, "tag:root")
check("friend can't tag the shared folder itself", r["code"] != 0 and tags(OT, owner) == [], r)
check("anonymous visitor can't tag", tag([f"{G}/a.txt"], None, "tag:x")["code"] != 0)
check("friend can't tag outside the share", tag([f"{G}/../Private/p.txt"], friend, "tag:x")["code"] != 0
      and tags(f"{MY}/Private/p.txt", owner) == [])
check("no tags without the option", tag([f"{S}/b.txt"], friend, "tag:x")["code"] != 0 and tag([f"{M}/dup.txt"], friend, "tag:x")["code"] != 0)
f1id, F1 = share(f"{MY}/solo.txt", owner, allow_tags=True)
check("no tags on a single-file share", tag([f"{F1}/solo.txt"], friend, "tag:x")["code"] != 0)

# ---------------------------------------------------------------- live refresh
class Live(threading.Thread):
    """An open web page: reads /file/events?live=true and keeps the names of the events."""

    def __init__(self, uri, token, client=None, live="true"):
        super().__init__(daemon=True)
        self.client, self.events, self.raw, self.answer = client or str(uuid.uuid4()), [], b"", None
        headers = {"X-Cr-Client-Id": self.client, "Accept-Encoding": "gzip"}
        if token:
            headers["Authorization"] = "Bearer " + token
        self.request = urllib.request.Request(f"{API}/file/events?live={live}&uri={urllib.parse.quote(uri)}", headers=headers)
        self.start()
        until = time.time() + 10
        while not self.events and self.answer is None and time.time() < until:
            time.sleep(0.05)

    def run(self):
        try:
            self.response = urllib.request.urlopen(self.request, timeout=40)
            if not self.response.headers["Content-Type"].startswith("text/event-stream"):
                self.answer = json.loads(self.response.read())
                return
            for line in self.response:
                self.raw += line
                if line.startswith(b"event:"):
                    self.events.append(line[6:].strip().decode())
        except Exception as e:
            self.answer = self.answer or str(e)

    def changed(self):
        return self.events.count("changed")

    def leave(self):
        self.response.fp.raw._sock.shutdown(socket.SHUT_RDWR)


req("POST", "/file/create", {"uri": f"{MY}/Live/Sub", "type": "folder"}, owner)
OL = f"{MY}/Live"
lid, L = share(OL, owner, allow_upload=True, allow_manage=True)
pages = dict(owner=Live(OL, owner), same=Live(OL, owner), friend=Live(L, friend), parent=Live(MY, owner), sub=Live(f"{OL}/Sub", owner))
check("open pages are connected", all(p.events == ["subscribed"] for p in pages.values()), {k: (p.events, p.answer) for k, p in pages.items()})
for name, r in {"anonymous": Live(L, None), "unknown share": Live("cloudreve://nope@share", friend), "someone else's folder": Live(f"cloudreve://{me[owner]}@my/Live", friend),
                "single-file share": Live(F1, friend)}.items():
    check(f"live events refused: {name}", not r.events and r.answer, (r.events, r.answer))
for i in range(3):
    upload(f"{L}/live-secret{i}.txt", friend, policy=spol)
req("POST", "/file/create", {"uri": f"{OL}/by-owner", "type": "folder"}, owner, client=pages["same"].client)
time.sleep(6.5)
count = {k: p.changed() for k, p in pages.items()}
check("uploads are announced once, in this folder only", count == dict(owner=1, same=1, friend=1, parent=0, sub=0), count)
raw = b"".join(p.raw for p in pages.values())
check("events say nothing about the files", b"live-secret" not in raw and b"file_id" not in raw, raw[:300])
move([f"{L}/live-secret0.txt"], f"{L}/Sub", friend)
rename(f"{OL}/by-owner", "renamed", owner, client=pages["same"].client)
time.sleep(6.5)
count = {k: p.changed() for k, p in pages.items()}
check("moves reach both folders, nothing above", count["owner"] == 2 and count["sub"] == 1 and count["parent"] == 0, count)
req("POST", "/file/create", {"uri": f"{OL}/mine", "type": "folder"}, owner, client=pages["same"].client)
time.sleep(6.5)
after = {k: p.changed() for k, p in pages.items()}
check("a page isn't told about its own changes, the others are", after["same"] == count["same"] and after["owner"] == count["owner"] + 1, (count, after))
again = Live(OL, owner, pages["owner"].client)
pages["owner"].leave()
time.sleep(0.5)
upload(f"{L}/late.txt", friend, policy=spol)
time.sleep(6.5)
check("reconnecting before the old connection ends works", again.events == ["subscribed", "changed"], again.events)
for p in [again, *[v for k, v in pages.items() if k != "owner"]]:
    p.leave()
time.sleep(0.5)
upload(f"{L}/unseen.txt", friend, policy=spol)
back = Live(OL, owner, again.client)
time.sleep(1)
check("nothing is kept for a page that left", back.events == ["subscribed"], back.events)
back.leave()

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

# ---------------------------------------------------------------- link previews (Discord and others)
BOT = "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)"


def og(link, prop, ua=BOT):
    """The path and query of a preview page's tag, or None."""
    html = fetch(link, ua)[2].decode()
    m = re.search(r'<meta property="%s" content="([^"]*)"' % re.escape(prop), html)
    if not m:
        return None
    u = urllib.parse.urlparse(unescape(m.group(1)))
    return u.path + ("?" + u.query if u.query else "") if u.scheme.startswith("http") else m.group(1)


pw = "secret123"
if args.media:
    clip = f"{MY}/Rewind/Deadlock/clip.mp4"
    vid, _ = share(clip, owner)
    lid, _ = share(clip, owner, is_private=True, password=pw)
    img = og(f"/s/{vid}", "og:image")
    check("preview image is under the share link", img and img.startswith(f"/s/{vid}/preview/image?sign="), img)
    code, h, body = fetch(img, "anything")
    check("preview image is the clip's thumbnail", code == 200 and h["Content-Type"].startswith("image/")
          and body[:2] in (b"\xff\xd8", b"\x89P", b"RI"), (code, dict(h)))
    icon = fetch(og(f"/s/{sid}", "og:image"))
    check("a folder's preview image is the site icon", icon[0] == 200 and icon[2][:4] == b"\x89PNG" and icon[2] != body, icon[:2])
    code, h, zipped = fetch(img, "x", **{"Accept-Encoding": "gzip"})
    check("preview images aren't compressed again", code == 200 and not h.get("Content-Encoding") and zipped == body)

    path, sign = img.split("?")
    check("no preview image without its signature", fetch(path)[0] == 403 and fetch(path + "?sign=x:0")[0] == 403)
    check("a signature only works for its own share", fetch(f"/s/{sid}/preview/image?{sign}")[0] == 403)
    locked = og(f"/s/{lid}", "og:image")
    check("without the password, the image is only the site icon", fetch(locked)[2] == icon[2])
    open_ = og(f"/s/{lid}/{pw}", "og:image")
    check("with the password in the link, it's the thumbnail", fetch(open_)[2] == body, open_)
    check("a wrong password only gives the site icon", fetch(og(f"/s/{lid}/wrong", "og:image"))[2] == icon[2])
    check("a visitor's browser is still redirected", fetch(f"/s/{vid}")[0] == 302 and fetch(f"/s/{lid}/{pw}")[0] == 302)
    data = open(os.path.join(args.media, "clip.mp4"), "rb").read()
    film = og(f"/s/{vid}", "og:video")
    tags_ = [og(f"/s/{vid}", "og:video:" + k) for k in ("type", "width", "height")]
    check("a video share can be played in the preview", film and film.startswith(f"/s/{vid}/preview/video?sign=")
          and tags_ == ["video/mp4", "320", "240"], (film, tags_))
    used = lambda: next(s for s in req("GET", "/share?page_size=50", token=owner)["data"]["shares"] if s["id"] == vid).get("downloaded", 0)
    before = used()
    code, h, got = fetch(film, "anything", **{"Accept-Encoding": "gzip"})
    check("the preview video is the file itself", code == 200 and h["Content-Type"] == "video/mp4" and got == data and not h.get("Content-Encoding"), (code, dict(h)))
    code, h, got = fetch(film, "x", Range="bytes=100-199")
    check("partial requests work", code == 206 and got == data[100:200] and h["Content-Range"] == f"bytes 100-199/{len(data)}", (code, dict(h)))
    check("previews don't count as downloads", used() == before, (before, used()))
    path, vsign = film.split("?")
    check("no video without its own signature", [fetch(path)[0], fetch(f"{path}?{sign}")[0], fetch(f"/s/{sid}/preview/video?{vsign}")[0]] == [403] * 3)
    limited, _ = share(clip, owner, downloads=2)
    check("no video for a share with a download limit", og(f"/s/{limited}", "og:video") is None and og(f"/s/{limited}", "og:image") is not None)
    req("POST", f"/share/{vid}", {"uri": clip, "downloads": 2}, owner)
    check("a limit set later stops the video", fetch(film)[0] == 404)
    req("POST", f"/share/{vid}", {"uri": clip}, owner)
    check("the password must be in the link", og(f"/s/{lid}", "og:video") is None and og(f"/s/{lid}/wrong", "og:video") is None
          and fetch(og(f"/s/{lid}/{pw}", "og:video"))[2] == data)
    check("folders and other files have no video", og(f"/s/{sid}", "og:video") is None and og(f"/s/{F1.split('//')[1].split('@')[0]}", "og:video") is None)
    short, _ = share(clip, owner, expire=2)
    sfilm = og(f"/s/{short}", "og:video")
    ok_before = fetch(sfilm)[0]
    time.sleep(2.5)
    check("an expired share stops the video", ok_before == 200 and fetch(sfilm)[0] == 404, ok_before)
    req("DELETE", f"/share/{vid}", token=owner)
    check("once the share is deleted, its preview is gone", fetch(img)[0] == 404 and fetch(film)[0] == 404)
check("a preview of an unknown share says so", "Invalid Link" in fetch("/s/zzzzzz", BOT)[2].decode())

# ---------------------------------------------------------------- undo a deletion
def undo(code, token):
    return req("POST", "/file/undo", {"undo": code}, token)["code"]


U = f"{MY}/Undo"
for p in ["Undo", "Undo/Sub", "Undo/Sub/In"]:
    req("POST", "/file/create", {"uri": f"{MY}/{p}", "type": "folder"}, owner)
for p in ["a.txt", "b.txt", "c.txt", "Sub/d.txt", "Sub/In/e.txt"]:
    upload(f"{U}/{p}", owner, p.encode(), policy)
uid, US = share(U, owner, allow_upload=True, allow_manage=True)

r = delete([f"{U}/a.txt", f"{U}/Sub"], owner)
code = (r.get("data") or {}).get("undo")
check("deleting gives a code to undo it", r["code"] == 0 and code and names(U, owner) == ["b.txt", "c.txt"], r)
check("somebody else can't use the code", undo(code, friend) == 49003 and undo(code, None) == 401)
check("undo puts files and folders back", undo(code, owner) == 0 and names(U, owner) == ["Sub", "a.txt", "b.txt", "c.txt"]
      and names(f"{U}/Sub/In", owner) == ["e.txt"])
check("restored items have no trash marks", not [k for k in file_info(f"{U}/a.txt", owner).get("metadata") or {} if k.startswith("sys:")])
check("a code works only once", undo(code, owner) == 49003 and undo(str(uuid.uuid4()), owner) == 49003 and undo("x", owner) != 0)
r = delete([f"{U}/c.txt"], owner, skip_soft_delete=True)
check("a permanent deletion can't be undone", r["code"] == 0 and not r.get("data"), r)

code = delete([f"{US}/a.txt", f"{US}/Sub/d.txt"], friend)["data"]["undo"]
check("the code doesn't tell where files went", "trash" not in json.dumps(code) and len(code) == 36, code)
check("the owner can't use a friend's code", undo(code, owner) == 49003)
check("a friend can undo what they deleted in a share", undo(code, friend) == 0 and "a.txt" in names(U, owner)
      and names(f"{U}/Sub", owner) == ["In", "d.txt"])
code = delete([f"{US}/a.txt"], friend)["data"]["undo"]
upload(f"{U}/a.txt", owner, b"new one", policy)
check("undo never replaces a newer file", undo(code, friend) != 0 and file_info(f"{U}/a.txt", owner)["size"] == 7)
check("what couldn't be restored stays in the trash", any(p.endswith("/Undo/a.txt") for p in trash(owner)))
code = delete([f"{US}/b.txt"], friend)["data"]["undo"]
req("POST", f"/share/{uid}", {"uri": U, "allow_upload": True}, owner)
check("no undo once the share doesn't allow deleting anymore", undo(code, friend) != 0 and "b.txt" not in names(U, owner))
req("POST", f"/share/{uid}", {"uri": U, "allow_upload": True, "allow_manage": True}, owner)
upload(f"{U}/z.txt", owner, b"z", policy)
code = delete([f"{US}/z.txt"], friend)["data"]["undo"]
req("DELETE", f"/share/{uid}", token=owner)
check("no undo once the share is gone", undo(code, friend) != 0 and "z.txt" not in names(U, owner))
upload(f"{U}/y.txt", owner, b"y", policy)
code = delete([f"{U}/y.txt"], owner)["data"]["undo"]
req("POST", "/file/restore", {"uris": [next(v for k, v in trash(owner).items() if k.endswith("/Undo/y.txt"))]}, owner)
check("nothing to undo once restored by hand", undo(code, owner) != 0 and "y.txt" in names(U, owner))

# ---------------------------------------------------------------- favourites
STAR = "customize:starred"


def star(uri, token, on=True):
    return req("PATCH", "/file/metadata", {"uris": [uri], "patches": [{"key": STAR, "value": "", "remove": not on}]}, token)["code"]


def listing(uri, token, **q):
    return req("GET", "/file?" + urllib.parse.urlencode({"uri": uri, "page": 0, **q}), token=token)["data"]


V = f"{MY}/Fav"
for p in ["Fav", "Fav/A", "Fav/A/B", "Fav/Plain"]:
    req("POST", "/file/create", {"uri": f"{MY}/{p}", "type": "folder"}, owner)
for p in ["1.txt", "2.txt", "3.txt", "4.txt", "5.txt", "A/B/deep.txt", "A/other.txt", "Plain/p.txt"]:
    upload(f"{V}/{p}", owner, p.encode(), policy)
vsid, VS = share(V, owner, allow_upload=True, allow_manage=True, allow_tags=True, share_view=True)
date = file_info(f"{V}/3.txt", owner)["updated_at"]
check("the owner stars files and folders", [star(f"{V}/{p}", owner) for p in ("3.txt", "5.txt", "A/B/deep.txt")] == [0] * 3
      and STAR in file_info(f"{V}/3.txt", owner)["metadata"])
check("a star doesn't change the modified date", file_info(f"{V}/3.txt", owner)["updated_at"] == date)
check("a friend can't star, unstar or see stars", star(f"{VS}/1.txt", friend) != 0 and star(f"{VS}/3.txt", friend, False) != 0
      and STAR not in json.dumps(listing(VS, friend)) and STAR not in json.dumps(req("GET", "/file/info?" + urllib.parse.urlencode({"uri": f"{VS}/3.txt"}), token=friend)))
fav = [f["name"] for f in listing(f"{MY}?category=starred", owner)["files"]]
check("the favourites page lists them all, whatever the folder", sorted(fav) == ["3.txt", "5.txt", "deep.txt"], fav)
check("everybody has their own favourites", listing(f"{MY}?category=starred", friend)["files"] == [])
found = [listing(f"{VS}?" + q, friend)["files"] for q in ("category=starred", "meta_customize%3Astarred=", "exact_meta_customize%3Astarred=")]
check("favourites can't be searched through a share", found == [[], [], []], found)

want = ["A", "Plain", "3.txt", "5.txt", "1.txt", "2.txt", "4.txt"]
full = listing(V, owner, order_by="starred", order_direction="desc")
got = [f["name"] for f in full["files"]]
check("favourites first, then by name, folders before files", got == want and "starred" in full["props"]["order_by_options"], got)
paged, token = [], ""
for _ in range(9):
    d = listing(V, owner, order_by="starred", order_direction="desc", page_size=2, next_page_token=token)
    paged += [f["name"] for f in d["files"]]
    token = d["pagination"].get("next_token") or d["pagination"].get("next_page_token") or ""
    if not token:
        break
check("same order page by page", paged == want, paged)
req("PATCH", "/file/view", {"uri": V, "view": {"page_size": 50, "order": "starred", "order_direction": "desc", "view": "grid"}}, owner)
for q in ({"order_by": "starred", "order_direction": "desc"}, {}):
    d = listing(VS, friend, **q)
    got = [f["name"] for f in d["files"] if f["type"] == 0]
    check("the order doesn't tell friends" + ("" if q else ", even with the owner's view"),
          got in (["1.txt", "2.txt", "3.txt", "4.txt", "5.txt"], ["5.txt", "4.txt", "3.txt", "2.txt", "1.txt"])
          and "starred" not in json.dumps(d["props"]) and (d.get("view") or {}).get("order") != "starred", (got, d.get("view")))

r = delete([f"{V}/1.txt", f"{V}/3.txt"], owner)
check("deleting a favourite asks first, and deletes nothing", r["code"] == 49001 and r["data"]["names"] == ["3.txt"] and r["data"]["count"] == 1
      and {"1.txt", "3.txt"} <= set(names(V, owner)), r)
r = delete([f"{V}/A"], owner)
check("so does a folder with one inside", r["code"] == 49001 and r["data"]["names"] == ["deep.txt"] and "A" in names(V, owner), r)
r = delete([f"{V}/3.txt"], owner, skip_soft_delete=True)
check("so does a permanent deletion", r["code"] == 49001 and "3.txt" in names(V, owner), r)
r = delete([f"{V}/4.txt"], owner)
check("other files don't ask", r["code"] == 0, r)
for target in ("3.txt", "A", "A/B"):
    r = delete([f"{VS}/{target}", f"{VS}/2.txt"], friend, confirm_starred=True)
    check(f"a friend can't delete {target}, even by insisting", r["code"] == 49002 and "names" not in r.get("data", {})
          and "2.txt" in names(V, owner) and "deep.txt" in names(f"{V}/A/B", owner), r)
check("a friend can delete the rest", delete([f"{VS}/Plain"], friend)["code"] == 0)
check("a friend can still rename and move a favourite", rename(f"{VS}/5.txt", "five.txt", friend)["code"] == 0
      and move([f"{VS}/five.txt"], f"{VS}/A", friend)["code"] == 0 and STAR in file_info(f"{V}/A/five.txt", owner)["metadata"])
r = delete([f"{V}/3.txt"], owner, confirm_starred=True)
check("once confirmed, the favourite is deleted", r["code"] == 0 and "3.txt" not in names(V, owner), r)
check("undo brings the star back too", undo(r["data"]["undo"], owner) == 0 and STAR in file_info(f"{V}/3.txt", owner)["metadata"])
move([f"{V}/3.txt"], f"{V}/A", owner, copy=True)
check("a copy isn't a favourite", STAR not in (file_info(f"{V}/A/3.txt", owner).get("metadata") or {}))

acc = req("PUT", "/devices/dav", {"uri": V, "name": "e2e"}, owner)["data"]
basic = {"Authorization": "Basic " + base64.b64encode(f"owner{run}@example.com:{acc['password']}".encode()).decode()}


def dav(method, path, **headers):
    r = urllib.request.Request(args.base.rstrip("/") + "/dav/" + path, method=method, headers={**basic, **headers})
    try:
        return urllib.request.urlopen(r, timeout=30).status
    except urllib.error.HTTPError as e:
        return e.code


check("WebDAV can't delete a favourite", dav("DELETE", "3.txt") == 403 and dav("DELETE", "A") == 403 and "3.txt" in names(V, owner))
check("nor replace it", dav("MOVE", "1.txt", Destination=args.base.rstrip("/") + "/dav/3.txt") == 403 and {"1.txt", "3.txt"} <= set(names(V, owner)))
check("it still deletes other files", dav("DELETE", "1.txt") == 204)
check("unstarred, it can be deleted without asking", star(f"{V}/3.txt", owner, False) == 0 and delete([f"{V}/3.txt"], owner)["code"] == 0)
delete([f"{V}/A"], owner, confirm_starred=True)
check("emptying the trash works with favourites in it", req("DELETE", "/file/trash", token=owner)["code"] == 0 and trash(owner) == {})

# ---------------------------------------------------------------- trim a video
def trim(uri, start, end, token, name=""):
    return req("POST", "/workflow/trim", {"uri": uri, "start": start, "end": end, "name": name}, token)


def task(tid, token, seconds=60):
    """The task once it's over."""
    limit = time.time() + seconds
    while time.time() < limit:
        tasks = req("GET", "/workflow?page_size=100&category=general", token=token)["data"]["tasks"]
        t = next((t for t in tasks if t["id"] == tid), None)
        if t and t["status"] in ("completed", "error", "canceled"):
            return t
        time.sleep(0.3)
    return t


def content(uri, token):
    url = req("POST", "/file/url", {"uris": [uri], "download": True}, token)["data"]["urls"][0]["url"]
    u = urllib.parse.urlparse(url)
    return fetch(u.path + "?" + u.query)[2]


def mp4(data):
    """Duration in seconds and kinds of tracks of an MP4 file."""
    def boxes(lo, hi):
        while lo + 8 <= hi:
            size, kind = int.from_bytes(data[lo:lo + 4], "big"), data[lo + 4:lo + 8]
            head = 8
            if size == 1:
                size, head = int.from_bytes(data[lo + 8:lo + 16], "big"), 16
            yield kind, lo + head, lo + size
            lo += max(size, 8)
    length, kinds = 0, []
    for kind, lo, hi in boxes(0, len(data)):
        if kind != b"moov":
            continue
        for kind, lo2, hi2 in boxes(lo, hi):
            if kind == b"mvhd":
                off = lo2 + (20 if data[lo2] == 1 else 12)
                wide = 8 if data[lo2] == 1 else 4
                length = int.from_bytes(data[off + 4:off + 4 + wide], "big") / int.from_bytes(data[off:off + 4], "big")
            if kind == b"trak":
                for k, lo3, hi3 in boxes(lo2, hi2):
                    if k == b"mdia":
                        kinds += [data[a + 8:a + 12].decode() for k4, a, _ in boxes(lo3, hi3) if k4 == b"hdlr"]
    return length, sorted(kinds)


if args.media:
    media = {n: open(os.path.join(args.media, n), "rb").read() for n in ("multi.mp4", "odd.webm")}
    C = f"{MY}/Trim"
    for p in ["Trim", "Trim/Sub"]:
        req("POST", "/file/create", {"uri": f"{MY}/{p}", "type": "folder"}, owner)
    upload(f"{C}/multi.mp4", owner, media["multi.mp4"], policy)
    upload(f"{C}/odd.webm", owner, media["odd.webm"], policy)
    upload(f"{C}/notes.txt", owner, b"x", policy)
    upload(f"{C}/broken.mp4", owner, b"not a video" * 50, policy)
    upload(f"{C}/list.mp4", owner, b"ffconcat version 1.0\nfile /etc/passwd\n", policy)
    upload(f"{C}/list.ts", owner, b"#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\nfile:///etc/passwd\n#EXT-X-ENDLIST\n", policy)
    before = file_info(f"{C}/multi.mp4", owner)

    r = trim(f"{C}/multi.mp4", 1.35, 3.9, owner)
    done = task(r["data"]["id"], owner) if r["code"] == 0 else r
    check("a part of a video is saved next to it", done.get("status") == "completed" and "multi (trim).mp4" in names(C, owner), done)
    check("the task names both files", done["summary"]["props"]["src"].endswith("/multi.mp4") and done["summary"]["props"]["dst"].endswith("trim).mp4"), done)
    length, kinds = mp4(content(f"{C}/multi (trim).mp4", owner))
    check("cut exactly where asked, with every audio track", abs(length - 2.55) < 0.1 and kinds == ["soun"] * 3 + ["vide"], (length, kinds))
    after = file_info(f"{C}/multi.mp4", owner)
    check("the original is unchanged", content(f"{C}/multi.mp4", owner) == media["multi.mp4"]
          and after["updated_at"] == before["updated_at"] and after["primary_entity"] == before["primary_entity"])
    r = [trim(f"{C}/multi.mp4", 0, 1, owner, "best"), trim(f"{C}/multi.mp4", 5, 99, owner, "best.mp4"), trim(f"{C}/odd.webm", 0.5, 2, owner)]
    full = trim(f"{C}/multi.mp4", 0, 1, owner)
    states = [task(t["data"]["id"], owner)["status"] for t in r]
    check("three at a time per person", full["code"] == 49004, full)
    check("a taken name gets a number, nothing is replaced", states == ["completed"] * 3 and {"best.mp4", "best (2).mp4"} <= set(names(C, owner)), (states, names(C, owner)))
    lengths = sorted(round(mp4(content(f"{C}/{n}", owner))[0], 1) for n in ("best.mp4", "best (2).mp4"))
    check("an end after the video's own stops there", lengths == [1.0, 1.0], lengths)
    odd = mp4(content(f"{C}/odd (trim).mp4", owner))
    check("other formats, odd sizes and silent videos work", abs(odd[0] - 1.5) < 0.11 and odd[1] == ["vide"], odd)
    bad = [trim(f"{C}/multi.mp4", a, b, owner)["code"] for a, b in ((3, 2), (2, 2), (-1, 2), (0, 601), (0, 0))]
    check("wrong times are refused", 0 not in bad, bad)
    bad = [trim(f"{C}/{n}", 0, 1, owner, x)["code"] for n, x in (("notes.txt", ""), ("Sub", ""), ("missing.mp4", ""), ("multi.mp4", "a/b"), ("multi.mp4", "x" * 254))]
    check("wrong files and names are refused", 0 not in bad, bad)
    r = [task(trim(f"{C}/{n}", a, b, owner)["data"]["id"], owner) for n, a, b in (("multi.mp4", 50, 51), ("broken.mp4", 0, 1), ("list.mp4", 0, 1))]
    r.append(task(trim(f"{C}/list.ts", 0, 1, owner)["data"]["id"], owner))
    check("what isn't a video fails without a file", [t["status"] for t in r] == ["error"] * 4
          and not {"broken (trim).mp4", "list (trim).mp4"} & set(names(C, owner)), [t.get("error") for t in r])
    check("errors don't tell where files are stored", "/cloudreve" not in json.dumps(r) and "passwd" not in json.dumps(r), [t.get("error") for t in r])

    ro, RO = share(C, owner)
    check("no trimming in a share without uploads", trim(f"{RO}/multi.mp4", 0, 1, friend)["code"] != 0)
    up, UP = share(C, owner, allow_upload=True)
    check("nor for a visitor who isn't logged in", trim(f"{UP}/multi.mp4", 0, 1, None)["code"] == 401)
    r = trim(f"{UP}/multi.mp4", 1, 2, friend, "from a friend")
    done = task(r["data"]["id"], friend) if r["code"] == 0 else r
    f = file_info(f"{C}/from a friend.mp4", owner) if "from a friend.mp4" in names(C, owner) else {}
    who = [e.get("created_by", {}).get("id") for e in f.get("extended_info", {}).get("entities", []) if e["id"] == f["primary_entity"]]
    check("a friend who may upload can trim, and is shown as the one who did", done.get("status") == "completed" and who == [me[friend]], (done, who))
    check("the owner doesn't see a friend's task", r["data"]["id"] not in json.dumps(req("GET", "/workflow?page_size=100&category=general", token=owner)))
    lim, LIM = share(C, owner, allow_upload=True, limit_users=True, allowed_users=[])
    check("not if they aren't one of the chosen people", trim(f"{LIM}/multi.mp4", 0, 1, friend)["code"] != 0)
    one, ONE = share(f"{C}/multi.mp4", owner)
    check("nor from a share of the video alone", trim(ONE, 0, 1, friend)["code"] != 0 and trim(f"{ONE}/multi.mp4", 0, 1, friend)["code"] != 0)
    check("nor from somebody else's own files", trim(C.replace("//my", f"//{me[owner]}@my") + "/multi.mp4", 0, 1, friend)["code"] != 0)

print(f"{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)

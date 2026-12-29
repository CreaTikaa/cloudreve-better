# cloudreve-better

A small fork of [Cloudreve](https://github.com/cloudreve/cloudreve) (Community edition, GPL-3.0).

## What it changes

### "Allow uploads" on shared folders

The share dialog gets an **Allow uploads** checkbox (off by default, folders only). When it is on, any **logged-in** user who opens the share link can:

- upload files and folders into the shared folder (button, menu or drag and drop),
- create folders in it,
- rename any file or folder inside it (not the shared folder itself).

They still **cannot** overwrite, move or delete anything (see the next option), and anonymous visitors can never upload. Uploaded files belong to the share's owner and count against the owner's storage.

How it works:

- `inventory/types/types.go`: new `ShareProps.AllowUpload` (stored in the share's JSON props column, so no migration). It is ignored by the upstream build, so going back to the official image is safe.
- `pkg/filemanager/fs/dbfs/share_navigator.go`: `uploadAllowed()` decides, and `Capabilities()` adds `CreateFile`/`UploadFile`/`RenameFile` only then.
- `pkg/filemanager/fs/dbfs/dbfs.go`: `getNavigator()` loads the share before checking a write capability; `shareUploadAllowed()` helper.
- Owner checks relaxed only in `PreValidateUpload`, `PrepareUpload` (new files only, never a new version of an existing file), `Create`, `Rename` (the shared folder itself stays protected as the share's root) and `CancelUploadSession` (only the uploader's own session). Every other owner-only check is unchanged.
- Background work: thumbnails generated for a visitor (a system write that bypasses the owner check) are not caught by the no-overwrite guard, and media info of files uploaded through a share is extracted as the owner, on the owner's path (`pkg/filemanager/manager/mediameta.go`).
- Frontend: `patches/frontend/0001-share-allow-upload.patch`, applied to the `assets` submodule at build time.

An open page may keep showing the buttons after an option is turned off, but the server checks the share's current settings on every request.

### "Allow Manage" on shared folders

A second checkbox, **Allow Manage** (off by default, turns on "Allow uploads" too). The same logged-in users can then also:

- move files and folders within the shared folder (menu or drag and drop),
- delete files and folders inside it, including the owner's.

Limits:

- Deleted items go to the **owner's trash bin**, where only the owner can restore them, until the owner's group's trash retention expires (7 days by default). Permanent deletion through a share is always refused.
- Moves stay inside that one share: never to or from the visitor's own files or another share, and never onto an existing name.
- The shared folder itself cannot be moved, renamed or deleted. Copying is not possible.
- It applies to everyone logged in who has the link (and its password), unless you choose who (see "Only chosen people").

How it works:

- `ShareProps.AllowManage` (same JSON column, no migration); `CreateOrUpdateShare` drops it when uploads are off.
- `share_navigator.go`: `manageAllowed()`; `Capabilities()` then adds `SoftDelete`, but never `DeleteFile` (permanent).
- `manage.go`: owner checks relaxed in `SoftDelete` and in `MoveOrCopy`, where source and destination must be the same share.
- Frontend: `canManageInShare()` in `src/util/permission.ts`, part of patch 0001.

### "Allow tags" on shared folders

A third checkbox, **Allow tags** (off by default, works without uploads). Logged-in users who open the link can add tags to the files and folders inside it, and remove them, including the owner's. Every other metadata (icon, colour, custom properties, internal keys) stays refused, and so does the shared folder itself.

`ShareProps.AllowTags`; `tagAllowed()` in `share_navigator.go`; `shareTagAllowed()` in `dbfs.go` is the only exception to the owner check of `PatchMetadata`.

### "Only chosen people" on shared folders

Limits the three options above to up to 50 users of the site. Viewing and downloading don't change: that's still anyone with the link. The list is only visible to the share's owner.

`ShareProps.LimitUsers` and `AllowedUsers`: two fields, so that an empty list means nobody rather than everybody. One check, `contributorAllowed()` in `share_navigator.go`, covers uploads, manage and tags. Frontend for both options: patch 0006.

**Before going back to an older version or to the official image:** versions before this option ignore the list, so "Allow uploads" and "Allow Manage" would be open to every account again. Turn them off on limited shares first. (The official image ignores all of these options.)

### Who uploaded, who deleted

The details panel shows **Uploaded by**, and in the trash bin **Deleted by**, for files that someone else sent or deleted through a share. `SoftDelete` stores the latter as `sys:deleted_by`, removed on restore. Files deleted before this version show nothing. Frontend: patch 0005.

### Next, previous and autoplay in the video player

Buttons and **Shift+N** / **Shift+P**, in the order shown in the folder. The player's settings have "Play next automatically" (on by default, remembered per browser). Frontend only: patch 0004.

### Undo

After a move to the trash bin or a move to another folder, the message has an **Undo** button for 10 seconds. It also works in shares, only for what the person just did.

- A deletion returns a random code, valid once, for 10 minutes and for that account only (kept in the cache). `POST /api/v4/file/undo` restores what it stands for. Nothing about the owner's trash bin is given to a visitor, and the share's rights are checked again. See `service/explorer/undo.go`.
- Undoing a move simply moves the files back. Nothing is ever overwritten. Permanent deletions can't be undone.
- Frontend: patch 0008.

### Favorites

A star on your own files and folders (right click → **Add to favorites**), a **Favorites** page in the sidebar, and "Favorites first" in the sort menu (in "My files" only).

- Deleting a favorite, or a folder with one anywhere inside, has to be confirmed a second time. The **server** enforces it: without `confirm_starred` it deletes nothing and answers with code 49001 and the names. WebDAV and the desktop client can't ask, so they are refused. Emptying the trash bin isn't affected.
- Visitors of a share never see the stars, can't find them by searching or sorting, and can't delete favorites at all (code 49002).
- Stored as the metadata `customize:starred`, without changing the modified date. Copies aren't favorites. See `inventory/starred.go` and `checkStarred()` in `pkg/filemanager/fs/dbfs/manage.go`. Frontend: patch 0009.
- Older versions and the official image keep the stars but don't protect them, and send them to visitors' browsers.

### Trim a video

**Trim** in a video's right-click menu, or the scissors in the player: pick a start and an end, and a copy with just that part is saved in the same folder. Available on your own videos, and in shares with "Allow uploads" (following "Only chosen people").

- `POST /api/v4/workflow/trim` starts a `trim_video` task (`service/explorer/trim.go`, `pkg/filemanager/workflows/trim.go`). It shows in Background Tasks and starts again after a restart.
- The copy is always encoded again (H.264 and AAC in MP4, every audio track kept), because a cut without encoding can only start on a keyframe. Its bit rate is capped near the original's.
- The original is only read. If the name is taken, the copy gets a number. Rights are checked when asked and again when saving, and the copy counts as an upload by the person who made it.
- Limits: 10 minutes per copy, 3 waiting per person, one encoded at a time with 4 threads and low priority.
- ffmpeg only accepts real video containers (`-format_whitelist`), so that an uploaded playlist renamed to `.mp4` can't make it read other files.
- The queue of long tasks looks for work every 2 seconds instead of 10. Frontend: patch 0010.

### Fix: files missing in folders loaded page by page

When a page ended exactly on the last subfolder, upstream's next page skipped the first files of the folder (`inventory/file_utils.go`).

### Fixes for Cloudreve Desktop

- Access tokens are announced to expire 5 minutes before they do (a tenth of short lifetimes). Cloudreve Desktop refreshes by the PC's clock and asks to re-authorize when a request arrives with an expired token, so a clock a few seconds slow caused a prompt every hour. See `maxAccessExpiryMargin` in `pkg/auth/jwt.go`.
- A file that never had content accepts an upload whatever version the client says it replaces, instead of "File is updated during your edit" (`CreateEntity` in `pkg/filemanager/fs/dbfs/dbfs.go`). Files with content are checked as before.

### Live refresh

An open folder (yours or a share's) shows what others add, rename, move or delete, about 5 seconds later, for logged-in users. It waits while a video, dialog or menu is open, and offers a button instead when several pages of a big folder are loaded. Tag changes don't trigger it.

- `GET /api/v4/file/events?live=true`: like upstream's event stream for the desktop client, but only says `changed`, only for what's directly in the folder, keeps nothing once the page leaves, and ends after 30 minutes so that access is checked again. See `pkg/filemanager/eventhub/live.go`.
- The page is connected only while its tab is visible, and sends `X-Cr-Client-Id` with its requests so that it isn't told about its own changes.
- Uses the same settings as upstream's events (`fs_event_push_enabled`, `fs_event_push_debounce`). Frontend: patch 0007.

### Link previews in chat apps

For Discord and other apps that upstream recognises, the preview's image and video are served under the share link: `/s/<id>[/<password>]/preview/image` and `/preview/video`. A reverse proxy that blocks other countries can then let the preview bot reach `/s/` only.

- The addresses are signed, and the share is checked again on every request (deleted, expired, password).
- A share of a single `.mp4` or `.webm` file, up to 100 MB, can be played in the chat. Not if the share has a download limit, because previews aren't counted as downloads. A password-protected share needs the password in the link.
- See `middleware/share_preview_media.go`.

### Storage paths that follow the owner's folders

Two more variables for a storage policy's paths (Admin → Storage policy → edit → storage path), next to upstream's `{path}` and `{uid}`:

| Variable | Value |
|---|---|
| `{owner_path}` | the folder's path in its **owner's** files (storage path only) |
| `{owner_uid}` | the owner's user ID |

They matter when someone uploads through a share: `{path}` is relative to the shared folder and `{uid}` is the uploader, so one Cloudreve folder ends up spread over several folders on disk. With a storage path such as `/your/disk/{owner_path}`, a new top-level folder `Videos` is stored in `/your/disk/Videos/`, whoever uploads to it. In Docker, mount that disk into the container first.

Good to know:

- Nothing changes until a storage policy uses them, and only new uploads are affected.
- The folder on disk is created with the first file. Renaming or moving a folder in Cloudreve does not rename it on disk (same as upstream).
- The official image leaves these two variables as plain text in the path: remove them from the policies before going back to it.

How it works: `generateSavePath()` in `pkg/filemanager/fs/dbfs/dbfs.go`; variable list in the admin page: `patches/frontend/0002-owner-path-variables.patch`.

### Translations refresh after an update

Upstream keeps translations in the browser for 7 days without a version, so after an update new texts show up as raw keys (`modals.something`). Each build now carries its own ID and reloads them: `patches/frontend/0003-refresh-cached-translations.patch`.

## Automatic updates

`.github/workflows/better.yml` runs every day, on every push to `master`, and by hand (Actions → "Update and build cloudreve-better" → Run workflow):

1. If Cloudreve published a newer release and its official Docker image exists, it merges that release into `master`.
2. It runs the Go tests, builds the image and runs the end-to-end tests (`better/run-e2e.sh`).
3. Only if all of that passes, it pushes the merge, publishes `ghcr.io/creatikaa/cloudreve-better:<version>` (plus `<version>-<commit>` and `latest`) and opens an issue saying the version is ready.

If any step fails, nothing is pushed or published and an issue reports it. Deploying stays manual: on the server, `update-cloudreve.sh [version]` backs up the database, switches the image and checks the result.

The workflow cannot push a merge that changes files under `.github/workflows` (GitHub forbids it to the workflow's own token). If upstream ever adds workflows, merge that release by hand as below.

## Build

Only Docker is needed:

```sh
git submodule update --init assets
docker build -f Dockerfile.better \
  --build-arg VERSION=4.20.0 --build-arg COMMIT=$(git rev-parse --short HEAD) \
  -t cloudreve-better:4.20.0 .
```

`VERSION` must be the upstream release the branch is based on: the server refuses a frontend whose version differs from its own, and the runtime is the official `cloudreve/cloudreve:<VERSION>` image with only the server binary replaced.

## Tests

Go tests (from the repo root; the server embeds the frontend, so an empty placeholder is needed to compile):

```sh
[ -f application/statics/assets.zip ] || : > application/statics/assets.zip
docker run --rm -e GOFLAGS=-buildvcs=false -v "$PWD":/src -w /src golang:1.26 \
  go test ./inventory/... ./middleware/... ./pkg/auth/ ./pkg/filemanager/eventhub/... ./pkg/filemanager/fs/dbfs/... ./service/explorer/... ./pkg/filemanager/manager/... ./pkg/filemanager/workflows/... ./service/share/...
```

End-to-end tests of a built image, on a throwaway instance with Redis that is removed afterwards (needs Docker, curl and Python 3):

```sh
better/run-e2e.sh cloudreve-better:4.20.0 4.20.0
```

They sign up an owner, a friend and a third user, then check uploads, folders, renaming, moving, deleting (and the owner restoring), thumbnails and media info through a share, chosen users, tags, link previews, live refresh, undo, favorites, trimming, and everything that must stay forbidden (overwrite, permanent delete, leaving the share, the shared folder itself, shares with the options off, single-file shares, anonymous visitors). Never point `better/e2e.py` at a real instance.

## Updating by hand

When the workflow reports a failed merge or failed tests:

```sh
git fetch --no-recurse-submodules upstream --tags
git merge <new upstream tag>           # e.g. 4.21.0; fix conflicts if any
git submodule update --init assets     # moves assets to the commit upstream pins
for p in patches/frontend/*.patch; do git -C assets apply "$PWD/$p" || { echo "FAILED: $p"; break; }; done
git -C assets checkout . && git -C assets clean -fdq src   # back to a clean submodule
```

The patches build on each other, so they are tested by applying them in order.

If one no longer applies: commit the previous ones inside `assets/`, apply it by hand, fix the conflicts, regenerate it with `git -C assets add -N . && git -C assets diff > patches/frontend/<the patch>`, commit, and go on with the next. Then put `assets` back on its commit with `git submodule update --init --force assets`.

Run the tests, then push to `master`: the workflow builds, tests and publishes. Upstream releases include security fixes, so don't fall far behind.

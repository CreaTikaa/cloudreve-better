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
- It applies to everyone logged in who has the link (and its password), not to one chosen user.

How it works:

- `ShareProps.AllowManage` (same JSON column, no migration); `CreateOrUpdateShare` drops it when uploads are off.
- `share_navigator.go`: `manageAllowed()`; `Capabilities()` then adds `SoftDelete`, but never `DeleteFile` (permanent).
- `manage.go`: owner checks relaxed in `SoftDelete` and in `MoveOrCopy`, where source and destination must be the same share.
- Frontend: `canManageInShare()` in `src/util/permission.ts`, part of patch 0001.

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
  go test ./pkg/filemanager/fs/dbfs/... ./service/explorer/... ./pkg/filemanager/manager/... ./service/share/...
```

End-to-end tests of a built image, on a throwaway instance with Redis that is removed afterwards (needs Docker, curl and Python 3):

```sh
better/run-e2e.sh cloudreve-better:4.20.0 4.20.0
```

They sign up an owner and a friend, then check uploads, folders, renaming, moving, deleting (and the owner restoring), thumbnails and media info through a share, and everything that must stay forbidden (overwrite, permanent delete, leaving the share, the shared folder itself, shares with the options off, single-file shares, anonymous visitors). Never point `better/e2e.py` at a real instance.

## Updating by hand

When the workflow reports a failed merge or failed tests:

```sh
git fetch --no-recurse-submodules upstream --tags
git merge <new upstream tag>           # e.g. 4.21.0; fix conflicts if any
git submodule update --init assets     # moves assets to the commit upstream pins
git -C assets apply --check "$PWD"/patches/frontend/*.patch   # must succeed
```

If the frontend patch no longer applies, apply it by hand in `assets/`, fix the conflicts, and regenerate it with `git -C assets diff > patches/frontend/<the patch>` (one patch applied at a time), then `git -C assets checkout .`.

Run the tests, then push to `master`: the workflow builds, tests and publishes. Upstream releases include security fixes, so don't fall far behind.

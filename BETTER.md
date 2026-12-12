# cloudreve-better

A small fork of [Cloudreve](https://github.com/cloudreve/cloudreve) (Community edition, GPL-3.0).

## What it changes

### "Allow uploads" on shared folders

The share dialog gets an **Allow uploads** checkbox (off by default, folders only). When it is on, any **logged-in** user who opens the share link can:

- upload files and folders into the shared folder (button, menu or drag and drop),
- create folders in it,
- rename any file or folder inside it (not the shared folder itself).

They still **cannot** overwrite, move or delete anything, and anonymous visitors can never upload. Uploaded files belong to the share's owner and count against the owner's storage.

How it works:

- `inventory/types/types.go`: new `ShareProps.AllowUpload` (stored in the share's JSON props column, so no migration). It is ignored by the upstream build, so going back to the official image is safe.
- `pkg/filemanager/fs/dbfs/share_navigator.go`: `uploadAllowed()` decides, and `Capabilities()` adds `CreateFile`/`UploadFile` only then.
- `pkg/filemanager/fs/dbfs/dbfs.go`: `getNavigator()` loads the share before checking a write capability; `shareUploadAllowed()` helper.
- Owner checks relaxed only in `PreValidateUpload`, `PrepareUpload` (new files only, never a new version of an existing file), `Create` and `CancelUploadSession` (only the uploader's own session). Every other owner-only check is unchanged.
- Frontend: `patches/frontend/0001-share-allow-upload.patch`, applied to the `assets` submodule at build time.

Known limit: an already-open share page may keep its upload rights for up to 5 minutes (`ContextHintTTL`) after the toggle is turned off.

## Build

Only Docker is needed:

```sh
git submodule update --init assets
docker build -f Dockerfile.better \
  --build-arg VERSION=4.20.0 --build-arg COMMIT=$(git rev-parse --short HEAD) \
  -t cloudreve-better:4.20.0-share .
```

`VERSION` must be the upstream release the branch is based on: the server refuses a frontend whose version differs from its own.

Tests (from the repo root; the server embeds the frontend, so an empty placeholder is needed to compile):

```sh
[ -f application/statics/assets.zip ] || : > application/statics/assets.zip
docker run --rm -e GOFLAGS=-buildvcs=false -v "$PWD":/src -w /src golang:1.26 \
  go test ./pkg/filemanager/fs/dbfs/... ./service/explorer/... ./pkg/filemanager/manager/...
```

## Updating from upstream

```sh
git fetch upstream --tags
git rebase <new upstream tag>          # e.g. 4.21.0
git submodule update --init assets     # moves assets to the commit upstream pins
git -C assets apply --check ../patches/frontend/*.patch   # must succeed
```

If the frontend patch no longer applies, apply it by hand in `assets/`, fix the conflicts, and regenerate it with `git -C assets diff > patches/frontend/0001-share-allow-upload.patch`, then `git -C assets checkout .`.

Run the tests, then rebuild with the new `VERSION`. Upstream releases include security fixes, so don't fall far behind.

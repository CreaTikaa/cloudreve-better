package explorer

import (
	"context"
	"encoding/json"
	"fmt"

	"github.com/cloudreve/Cloudreve/v4/application/constants"
	"github.com/cloudreve/Cloudreve/v4/application/dependency"
	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/inventory"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs/dbfs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/manager"
	"github.com/cloudreve/Cloudreve/v4/pkg/hashid"
	"github.com/cloudreve/Cloudreve/v4/pkg/serializer"
	"github.com/gin-gonic/gin"
	"github.com/gofrs/uuid"
)

const (
	undoCachePrefix = "undo_delete_"
	undoTTL         = 10 * 60 // seconds
)

type (
	DeleteFileResponse struct {
		// Undo is a code to put the files back, for a few minutes
		Undo string `json:"undo,omitempty"`
	}

	UndoDeleteParameterCtx struct{}
	UndoDeleteService      struct {
		Undo string `json:"undo" binding:"required,uuid"`
	}

	// undoRecord stays on the server: visitors of a share never learn where things went in
	// the trash bin of its owner.
	undoRecord struct {
		UserID int        `json:"user"`
		Files  []undoFile `json:"files"`
	}
	undoFile struct {
		Uri       string `json:"uri"`
		OwnerID   int    `json:"owner"`
		TrashName string `json:"trash"`
	}
)

// rememberDeletion returns the code to undo a deletion, or nothing if it can't be undone.
func rememberDeletion(c *gin.Context, user *ent.User, trashed []fs.TrashedFile) string {
	if inventory.IsAnonymousUser(user) {
		return ""
	}

	dep := dependency.FromContext(c)
	record := undoRecord{UserID: user.ID}
	for _, t := range trashed {
		record.Files = append(record.Files, undoFile{Uri: t.Uri.String(), OwnerID: t.OwnerID, TrashName: t.TrashName})
	}
	content, err := json.Marshal(record)
	if err != nil {
		dep.Logger().Warning("Failed to marshal deleted files: %s", err)
		return ""
	}

	code := uuid.Must(uuid.NewV4()).String()
	if err := dep.KV().Set(undoCachePrefix+code, string(content), undoTTL); err != nil {
		dep.Logger().Warning("Failed to remember deleted files: %s", err)
		return ""
	}
	return code
}

// Restore puts back the files of a deletion the user just made. Each code works once.
func (s *UndoDeleteService) Restore(c *gin.Context) error {
	dep := dependency.FromContext(c)
	user := inventory.UserFromContext(c)
	expired := serializer.NewError(serializer.CodeUndoExpired, "This can't be undone anymore", nil)

	content, ok := dep.KV().Get(undoCachePrefix + s.Undo)
	if !ok {
		return expired
	}
	var record undoRecord
	if str, ok := content.(string); !ok || json.Unmarshal([]byte(str), &record) != nil || record.UserID != user.ID {
		return expired
	}
	if err := dep.KV().Delete(undoCachePrefix, s.Undo); err != nil {
		dep.Logger().Warning("Failed to forget deleted files: %s", err)
	}

	m := manager.NewFileManager(dep, user)
	defer m.Recycle()

	byOwner := make(map[int][]*fs.URI)
	checked := make(map[string]error)
	ae := serializer.NewAggregateError()
	for _, f := range record.Files {
		if f.OwnerID != user.ID {
			// Deleted through a share: it must still let this user delete there
			uri, err := fs.NewUriFromString(f.Uri)
			if err != nil {
				return serializer.NewError(serializer.CodeParamErr, "unknown uri", err)
			}
			folder := uri.DirUri()
			err, known := checked[folder.String()]
			if !known {
				_, err = m.Get(c, folder, dbfs.WithRequiredCapabilities(dbfs.NavigatorCapabilitySoftDelete))
				checked[folder.String()] = err
			}
			if err != nil {
				ae.Add(f.Uri, err)
				continue
			}
		}

		trashUri, err := fs.NewUriFromString(fmt.Sprintf("%s://%s/%s", constants.CloudreveScheme, constants.FileSystemTrash, f.TrashName))
		if err != nil {
			return serializer.NewError(serializer.CodeParamErr, "unknown uri", err)
		}
		byOwner[f.OwnerID] = append(byOwner[f.OwnerID], trashUri)
	}

	for ownerID, uris := range byOwner {
		if err := restoreAsOwner(c, dep, user, ownerID, uris); err != nil && !ae.Merge(err) {
			return fmt.Errorf("failed to undo: %w", err)
		}
	}
	return ae.Aggregate()
}

// restoreAsOwner restores files from the trash bin of ownerID, if user is who put them there.
func restoreAsOwner(c *gin.Context, dep dependency.Dep, user *ent.User, ownerID int, uris []*fs.URI) error {
	owner := user
	ctx := context.Context(c)
	if ownerID != user.ID {
		var err error
		ctx = context.WithValue(ctx, inventory.LoadUserGroup{}, true)
		owner, err = dep.UserClient().GetActiveByID(ctx, ownerID)
		if err != nil {
			return serializer.NewError(serializer.CodeDBError, "Failed to get owner", err)
		}
		ctx = context.WithValue(ctx, inventory.UserCtx{}, owner)
	}

	m := manager.NewFileManager(dep, owner)
	defer m.Recycle()

	deletedBy := hashid.EncodeUserID(dep.HashIDEncoder(), user.ID)
	for _, uri := range uris {
		file, err := m.Get(ctx, uri, dbfs.WithFilePublicMetadata())
		if err != nil || file.Metadata()[dbfs.MetadataDeletedBy] != deletedBy {
			return serializer.NewError(serializer.CodeUndoExpired, "This can't be undone anymore", err)
		}
	}

	return m.Restore(ctx, uris...)
}

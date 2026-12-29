package explorer

import (
	"path"
	"slices"
	"strings"
	"sync"

	"github.com/cloudreve/Cloudreve/v4/application/dependency"
	"github.com/cloudreve/Cloudreve/v4/ent/task"
	"github.com/cloudreve/Cloudreve/v4/inventory"
	"github.com/cloudreve/Cloudreve/v4/inventory/types"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs/dbfs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/manager"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/workflows"
	"github.com/cloudreve/Cloudreve/v4/pkg/queue"
	"github.com/cloudreve/Cloudreve/v4/pkg/serializer"
	"github.com/gin-gonic/gin"
)

type (
	// TrimVideoService saves a part of a video as a new one, next to it.
	TrimVideoService struct {
		Uri string `json:"uri" binding:"required"`
		// In seconds
		Start float64 `json:"start" binding:"min=0"`
		End   float64 `json:"end" binding:"required"`
		// Name of the new video, always an mp4
		Name string `json:"name" binding:"max=255"`
	}
	TrimVideoParamCtx struct{}
)

// Videos a user can have waiting or being trimmed
const maxPendingTrims = 3

// Counting the pending tasks and adding one has to be done in one go
var trimQueueLock sync.Mutex

func (service *TrimVideoService) CreateTrimTask(c *gin.Context) (*TaskResponse, error) {
	dep := dependency.FromContext(c)
	user := inventory.UserFromContext(c)
	m := manager.NewFileManager(dep, user)
	defer m.Recycle()

	uri, err := fs.NewUriFromString(service.Uri)
	if err != nil {
		return nil, serializer.NewError(serializer.CodeParamErr, "Invalid uri", err)
	}

	length := service.End - service.Start
	// Written so that NaN is refused too
	if !(length >= workflows.TrimMinSeconds && length <= workflows.TrimMaxSeconds) {
		return nil, serializer.NewError(serializer.CodeParamErr, "Invalid start or end", nil)
	}

	ext := path.Ext(uri.Name())
	if !slices.Contains(workflows.TrimExts, strings.ToLower(strings.TrimPrefix(ext, "."))) {
		return nil, serializer.NewError(serializer.CodeParamErr, "This file can't be trimmed", nil)
	}

	name := strings.TrimSpace(service.Name)
	if name == "" {
		name = strings.TrimSuffix(uri.Name(), ext) + " (trim)"
	}
	if strings.ContainsAny(name, "/\\") {
		return nil, serializer.NewError(serializer.CodeParamErr, "Invalid name", nil)
	}
	if !strings.EqualFold(path.Ext(name), ".mp4") {
		name += ".mp4"
	}

	file, err := m.Get(c, uri, dbfs.WithRequiredCapabilities(dbfs.NavigatorCapabilityDownloadFile), dbfs.WithNotRoot())
	if err != nil {
		return nil, err
	}
	if file.Type() != types.FileTypeFile {
		return nil, serializer.NewError(serializer.CodeParamErr, "Not a file", nil)
	}

	// The final size isn't known yet, it's checked again once the video is ready
	folder := uri.DirUri()
	if _, err := m.Get(c, folder, dbfs.WithRequiredCapabilities(dbfs.NavigatorCapabilityUploadFile)); err != nil {
		return nil, err
	}
	if err := m.PreValidateUpload(c, folder, fs.PreValidateFile{Name: name, Size: 1}); err != nil {
		return nil, err
	}

	trimQueueLock.Lock()
	defer trimQueueLock.Unlock()
	pending, err := dep.TaskClient().List(c, &inventory.ListTaskArgs{
		PaginationArgs: &inventory.PaginationArgs{PageSize: maxPendingTrims},
		Types:          []string{queue.TrimVideoTaskType},
		Status:         []task.Status{task.StatusQueued, task.StatusProcessing, task.StatusSuspending},
		UserID:         user.ID,
	})
	if err != nil {
		return nil, serializer.NewError(serializer.CodeDBError, "Failed to list tasks", err)
	}
	if len(pending.Tasks) >= maxPendingTrims {
		return nil, serializer.NewError(serializer.CodeTrimQueueFull, "Too many videos are waiting to be trimmed", nil)
	}

	t, err := workflows.NewTrimVideoTask(c, uri.String(), folder.JoinRaw(name).String(), service.Start, service.End)
	if err != nil {
		return nil, serializer.NewError(serializer.CodeCreateTaskError, "Failed to create task", err)
	}
	if err := dep.IoIntenseQueue(c).QueueTask(c, t); err != nil {
		return nil, serializer.NewError(serializer.CodeCreateTaskError, "Failed to queue task", err)
	}

	return BuildTaskResponse(t, nil, dep.HashIDEncoder()), nil
}

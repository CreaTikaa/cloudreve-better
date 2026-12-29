package middleware

import (
	"fmt"
	"net/http"
	"net/url"
	"path"
	"regexp"
	"strconv"
	"strings"

	"github.com/cloudreve/Cloudreve/v4/application/dependency"
	"github.com/cloudreve/Cloudreve/v4/inventory"
	"github.com/cloudreve/Cloudreve/v4/inventory/types"
	"github.com/cloudreve/Cloudreve/v4/pkg/auth"
	"github.com/cloudreve/Cloudreve/v4/pkg/cluster/routes"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/driver"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs/dbfs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/manager"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/manager/entitysource"
	"github.com/cloudreve/Cloudreve/v4/pkg/hashid"
	"github.com/cloudreve/Cloudreve/v4/service/explorer"
	"github.com/gin-gonic/gin"
)

// The media shown in link previews is served under the share link itself:
//
//	/s/<id>[/<password>]/preview/image?sign=...
//	/s/<id>[/<password>]/preview/video?sign=...
//
// so that a reverse proxy can let a preview bot reach /s/ and nothing else. The
// address is signed and only given in the preview page. The signature never expires,
// but the share is checked again on every request: once it is deleted, expired or used
// up, nothing is served anymore.

const (
	previewKindImage = "image"
	previewKindVideo = "video"
)

// maxPreviewVideoSize is the largest video played inside a chat app. Above, the preview
// only has the thumbnail.
const maxPreviewVideoSize = 100 << 20

// previewVideoTypes are the videos that chat apps can play as they are.
var previewVideoTypes = map[string]string{
	".mp4":  "video/mp4",
	".webm": "video/webm",
}

// SharePreviewMediaPattern matches the path of preview media. No file extension on
// purpose: proxies often cache "static assets" by extension, whatever the headers say.
const SharePreviewMediaPattern = `^/s/([A-Za-z0-9]+)(?:/([A-Za-z0-9]+))?/preview/(image|video)$`

const previewMediaCacheControl = "public, max-age=3600"

var sharePreviewMediaRegexp = regexp.MustCompile(SharePreviewMediaPattern)

type previewMediaRequest struct {
	shareID  string
	password string
	kind     string
}

func parsePreviewMediaPath(urlPath string) (previewMediaRequest, bool) {
	m := sharePreviewMediaRegexp.FindStringSubmatch(urlPath)
	if m == nil {
		return previewMediaRequest{}, false
	}
	return previewMediaRequest{shareID: m[1], password: m[2], kind: m[3]}, true
}

// signedPreviewMediaURL returns the address of a share's preview media, or an empty
// string if the share link can't have one.
func signedPreviewMediaURL(c *gin.Context, dep dependency.Dep, base *url.URL, id, password, kind string) string {
	u := routes.MasterShareUrl(base, id, password)
	u.Path = path.Join(u.Path, "preview", kind)
	if _, ok := parsePreviewMediaPath(u.Path); !ok {
		return ""
	}

	signed, err := auth.SignURI(c, dep.GeneralAuth(), u.String(), nil)
	if err != nil {
		return ""
	}
	return signed.String()
}

func servePreviewMedia(c *gin.Context, dep dependency.Dep, req previewMediaRequest) {
	defer c.Abort()

	if c.Request.Method != http.MethodGet && c.Request.Method != http.MethodHead {
		c.Status(http.StatusMethodNotAllowed)
		return
	}

	signed := *c.Request.URL
	if err := auth.CheckURI(c, dep.GeneralAuth(), &signed); err != nil {
		c.Status(http.StatusForbidden)
		return
	}

	shareInfo, err := loadPreviewShare(c, dep, req)
	if err != nil {
		c.Status(http.StatusNotFound)
		return
	}

	if req.kind == previewKindVideo {
		if serveShareVideo(c, dep, req, shareInfo) != nil {
			c.Status(http.StatusNotFound)
		}
		return
	}

	if serveShareThumbnail(c, dep, req, shareInfo) != nil {
		serveSiteIcon(c, dep)
	}
}

func loadPreviewShare(c *gin.Context, dep dependency.Dep, req previewMediaRequest) (*explorer.Share, error) {
	shareID, err := dep.HashIDEncoder().Decode(req.shareID, hashid.ShareID)
	if err != nil {
		return nil, err
	}
	return loadShareForOG(c, shareID, req.password)
}

// previewFileURI returns the URI of the file behind an unlocked single-file share.
func previewFileURI(req previewMediaRequest, shareInfo *explorer.Share) (*fs.URI, error) {
	if !shareInfo.Unlocked || shareInfo.SourceType == nil || *shareInfo.SourceType != types.FileTypeFile {
		return nil, fmt.Errorf("not an unlocked file share")
	}

	shareUri, err := fs.NewUriFromString(fs.NewShareUri(req.shareID, req.password))
	if err != nil {
		return nil, fmt.Errorf("failed to construct share uri: %w", err)
	}
	return shareUri.Join(shareInfo.Name), nil
}

// serveShareThumbnail writes the thumbnail of a single-file share. Nothing has been
// written if it returns an error.
func serveShareThumbnail(c *gin.Context, dep dependency.Dep, req previewMediaRequest, shareInfo *explorer.Share) error {
	uri, err := previewFileURI(req, shareInfo)
	if err != nil {
		return err
	}

	m := manager.NewFileManager(dep, inventory.UserFromContext(c))
	defer m.Recycle()

	thumb, err := m.Thumbnail(c, uri)
	if err != nil {
		return err
	}
	defer thumb.Close()

	c.Header("Cache-Control", previewMediaCacheControl)
	thumb.Serve(c.Writer, c.Request, entitysource.WithContext(c), entitysource.WithThumb(true))
	return nil
}

type previewVideo struct {
	entity        fs.Entity
	contentType   string
	width, height int
}

// sharePreviewVideo returns the video of a single-file share, if the preview may play it.
// Shares with a download limit never qualify: previews aren't counted as downloads, so
// they would get around the limit.
func sharePreviewVideo(c *gin.Context, m manager.FileManager, req previewMediaRequest, shareInfo *explorer.Share) (*previewVideo, error) {
	uri, err := previewFileURI(req, shareInfo)
	if err != nil {
		return nil, err
	}

	contentType, ok := previewVideoTypes[strings.ToLower(path.Ext(shareInfo.Name))]
	if !ok || shareInfo.RemainDownloads != nil || shareInfo.Size <= 0 || shareInfo.Size > maxPreviewVideoSize {
		return nil, fmt.Errorf("not a video for previews")
	}

	file, err := m.Get(c, uri, dbfs.WithFileEntities(), dbfs.WithFilePublicMetadata(),
		dbfs.WithRequiredCapabilities(dbfs.NavigatorCapabilityDownloadFile))
	if err != nil {
		return nil, err
	}

	video := &previewVideo{entity: file.PrimaryEntity(), contentType: contentType}
	if video.entity == nil {
		return nil, fs.ErrEntityNotExist
	}

	// Without its dimensions, a chat app can't make room for the player
	video.width, video.height = videoDimensions(file.Metadata())
	if video.width <= 0 || video.height <= 0 {
		return nil, fmt.Errorf("unknown video dimensions")
	}
	return video, nil
}

// videoDimensions reads the dimensions of the first video stream from the media info that
// Cloudreve extracted, or returns zeros.
func videoDimensions(metadata map[string]string) (width, height int) {
	for i := 0; i < 8; i++ {
		prefix := fmt.Sprintf("%s:stream_%d_video_", driver.MetaTypeStreamMedia, i)
		width, _ = strconv.Atoi(metadata[prefix+"width"])
		height, _ = strconv.Atoi(metadata[prefix+"height"])
		if width > 0 && height > 0 {
			return width, height
		}
	}
	return 0, 0
}

// serveShareVideo writes the video of a single-file share. Nothing has been written if it
// returns an error.
func serveShareVideo(c *gin.Context, dep dependency.Dep, req previewMediaRequest, shareInfo *explorer.Share) error {
	visitor := inventory.UserFromContext(c)
	m := manager.NewFileManager(dep, visitor)
	defer m.Recycle()

	video, err := sharePreviewVideo(c, m, req, shareInfo)
	if err != nil {
		return err
	}

	source, err := m.GetEntitySource(c, 0, fs.WithEntity(video.entity))
	if err != nil {
		return err
	}
	defer source.Close()

	opts := []entitysource.EntitySourceOption{entitysource.WithContext(c), entitysource.WithDisplayName(shareInfo.Name)}
	if group := visitor.Edges.Group; group != nil {
		opts = append(opts, entitysource.WithSpeedLimit(int64(group.SpeedLimit)))
	}
	c.Header("Content-Type", video.contentType)
	c.Header("Cache-Control", previewMediaCacheControl)
	source.Serve(c.Writer, c.Request, opts...)
	return nil
}

// siteIcon returns the site's large (or medium) icon as set by the admin.
func siteIcon(c *gin.Context, dep dependency.Dep) string {
	pwa := dep.SettingProvider().PWA(c)
	if pwa.LargeIcon != "" {
		return pwa.LargeIcon
	}
	return pwa.MediumIcon
}

func isAbsoluteURL(s string) bool {
	return strings.HasPrefix(s, "http://") || strings.HasPrefix(s, "https://")
}

// serveSiteIcon writes the site icon, for shares without a thumbnail such as folders.
func serveSiteIcon(c *gin.Context, dep dependency.Dep) {
	icon := siteIcon(c, dep)
	static := dep.ServerStaticFS()
	if icon == "" || isAbsoluteURL(icon) || static == nil {
		c.Status(http.StatusNotFound)
		return
	}

	f, err := static.Open(path.Clean("/" + icon))
	if err != nil {
		c.Status(http.StatusNotFound)
		return
	}
	defer f.Close()

	info, err := f.Stat()
	if err != nil || info.IsDir() {
		c.Status(http.StatusNotFound)
		return
	}

	c.Header("Cache-Control", previewMediaCacheControl)
	http.ServeContent(c.Writer, c.Request, info.Name(), info.ModTime(), f)
}

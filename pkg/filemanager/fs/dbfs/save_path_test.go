package dbfs

import (
	"testing"

	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs"
	"github.com/stretchr/testify/require"
)

func TestGenerateSavePathOwnerVars(t *testing.T) {
	uri := func(s string) *fs.URI {
		u, err := fs.NewUriFromString(s)
		require.NoError(t, err)
		return u
	}

	const (
		mine   = "cloudreve://my/Videos/Trip/a.mp4"
		shared = "cloudreve://abc@share/Trip/a.mp4" // "Videos" is the shared folder
	)
	tests := []struct {
		name, rule, file, target, owner, want string
		uploader                              int
	}{
		{"owner", "/data/{owner_path}", "{originname}", mine, mine, "/data/Videos/Trip/a.mp4", 1},
		{"visitor lands in the owner's folder", "/data/{owner_path}", "{originname}", shared, mine, "/data/Videos/Trip/a.mp4", 2},
		{"{path} keeps its meaning", "/data/{path}", "{originname}", shared, mine, "/data/Trip/a.mp4", 2},
		{"owner and uploader IDs", "/data/{owner_uid}/{uid}", "{owner_uid}_{uid}", shared, mine, "/data/1/2/1_2", 2},
		{"owner's root", "/data/{owner_path}", "{originname}", "cloudreve://my/a.mp4", "cloudreve://my/a.mp4", "/data/a.mp4", 1},
		{"values are not expanded again", "/data/{owner_path}", "x", "cloudreve://my/%7Bowner_uid%7D/a", "cloudreve://my/%7Bowner_uid%7D/a", "/data/{owner_uid}/x", 1},
		{"path is not available in file names", "/data", "{owner_path}", mine, mine, "/data/{owner_path}", 1},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			policy := &ent.StoragePolicy{DirNameRule: tt.rule, FileNameRule: tt.file}
			req := &fs.UploadRequest{Props: &fs.UploadProps{Uri: uri(tt.target)}}
			require.Equal(t, tt.want, generateSavePath(policy, req, &ent.User{ID: tt.uploader}, uri(tt.owner), 1))
		})
	}
}

package dbfs

import (
	"strings"
	"testing"

	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/inventory/types"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs"
	"github.com/stretchr/testify/require"
)

func TestShareNavigatorUploadAllowed(t *testing.T) {
	tests := []struct {
		name        string
		singleFile  bool
		userID      int
		props       *types.ShareProps
		unloaded    bool
		wantAllowed bool
	}{
		{name: "uploads on, logged-in visitor", userID: 2, props: &types.ShareProps{AllowUpload: true}, wantAllowed: true},
		{name: "uploads off", userID: 2, props: &types.ShareProps{}},
		{name: "no props", userID: 2},
		{name: "anonymous visitor", userID: 0, props: &types.ShareProps{AllowUpload: true}},
		{name: "owner", userID: 1, props: &types.ShareProps{AllowUpload: true}},
		{name: "single file share", singleFile: true, userID: 2, props: &types.ShareProps{AllowUpload: true}},
		{name: "share not loaded yet", userID: 2, props: &types.ShareProps{AllowUpload: true}, unloaded: true},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			n, _ := newShareNavigatorForTest(t, tt.singleFile, tt.userID)
			n.share.Props = tt.props
			if tt.unloaded {
				n.share = nil
			}

			require.Equal(t, tt.wantAllowed, n.uploadAllowed())
			require.Equal(t, tt.wantAllowed, (&DBFS{}).shareUploadAllowed(n))

			capability := n.Capabilities(false).Capability
			for _, c := range []NavigatorCapability{NavigatorCapabilityUploadFile, NavigatorCapabilityCreateFile, NavigatorCapabilityRenameFile} {
				require.Equal(t, tt.wantAllowed, capability.Enabled(int(c)), "capability %d", c)
			}

			// Reading is unaffected, and destructive actions are never granted.
			require.True(t, capability.Enabled(int(NavigatorCapabilityListChildren)))
			require.True(t, capability.Enabled(int(NavigatorCapabilityDownloadFile)))
			for _, c := range []NavigatorCapability{NavigatorCapabilityDeleteFile, NavigatorCapabilitySoftDelete,
				NavigatorCapabilityShare} {
				require.False(t, capability.Enabled(int(c)), "capability %d", c)
			}
		})
	}
}

func TestShareNavigatorManageAllowed(t *testing.T) {
	both := &types.ShareProps{AllowUpload: true, AllowManage: true}
	tests := []struct {
		name        string
		singleFile  bool
		userID      int
		props       *types.ShareProps
		unloaded    bool
		wantAllowed bool
	}{
		{name: "manage on, logged-in visitor", userID: 2, props: both, wantAllowed: true},
		{name: "uploads only", userID: 2, props: &types.ShareProps{AllowUpload: true}},
		{name: "manage without uploads", userID: 2, props: &types.ShareProps{AllowManage: true}},
		{name: "no props", userID: 2},
		{name: "anonymous visitor", userID: 0, props: both},
		{name: "owner", userID: 1, props: both},
		{name: "single file share", singleFile: true, userID: 2, props: both},
		{name: "share not loaded yet", userID: 2, props: both, unloaded: true},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			n, _ := newShareNavigatorForTest(t, tt.singleFile, tt.userID)
			n.share.Props = tt.props
			if tt.unloaded {
				n.share = nil
			}

			require.Equal(t, tt.wantAllowed, n.manageAllowed())
			require.Equal(t, tt.wantAllowed, (&DBFS{}).shareManageAllowed(n))

			capability := n.Capabilities(false).Capability
			require.Equal(t, tt.wantAllowed, capability.Enabled(int(NavigatorCapabilitySoftDelete)))
			if tt.wantAllowed {
				// It extends uploads
				for _, c := range []NavigatorCapability{NavigatorCapabilityUploadFile, NavigatorCapabilityCreateFile, NavigatorCapabilityRenameFile} {
					require.True(t, capability.Enabled(int(c)), "capability %d", c)
				}
			}

			// Never permanent deletion, nor sharing further.
			for _, c := range []NavigatorCapability{NavigatorCapabilityDeleteFile, NavigatorCapabilityShare} {
				require.False(t, capability.Enabled(int(c)), "capability %d", c)
			}
		})
	}
}

func TestShareNavigatorLimitUsers(t *testing.T) {
	all := func(users ...int) *types.ShareProps {
		return &types.ShareProps{AllowUpload: true, AllowManage: true, AllowTags: true, LimitUsers: true, AllowedUsers: users}
	}
	tests := []struct {
		name   string
		userID int
		props  *types.ShareProps
		want   bool
	}{
		{name: "on the list", userID: 2, props: all(3, 2), want: true},
		{name: "not on the list", userID: 4, props: all(3, 2)},
		{name: "empty list means nobody", userID: 2, props: all()},
		{name: "anonymous, even if listed", userID: 0, props: all(0, 2)},
		{name: "list ignored while the limit is off", userID: 4,
			props: &types.ShareProps{AllowUpload: true, AllowManage: true, AllowTags: true, AllowedUsers: []int{2}}, want: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			n, _ := newShareNavigatorForTest(t, false, tt.userID)
			n.share.Props = tt.props
			require.Equal(t, tt.want, n.uploadAllowed())
			require.Equal(t, tt.want, n.manageAllowed())
			require.Equal(t, tt.want, n.tagAllowed())

			capability := n.Capabilities(false).Capability
			for _, c := range []NavigatorCapability{NavigatorCapabilityUploadFile, NavigatorCapabilitySoftDelete, NavigatorCapabilityUpdateMetadata} {
				require.Equal(t, tt.want, capability.Enabled(int(c)), "capability %d", c)
			}
			require.True(t, capability.Enabled(int(NavigatorCapabilityListChildren)))
		})
	}
}

func TestShareNavigatorTagAllowed(t *testing.T) {
	tag := []fs.MetadataPatch{{Key: "tag:Ace", Value: "#ff0000"}, {Key: "tag:Fail", Remove: true}}
	f := &DBFS{}

	n, _ := newShareNavigatorForTest(t, false, 2)
	n.share.Props = &types.ShareProps{AllowTags: true}
	require.True(t, f.shareTagAllowed(n, tag))
	require.False(t, n.uploadAllowed())
	capability := n.Capabilities(false).Capability
	require.True(t, capability.Enabled(int(NavigatorCapabilityUpdateMetadata)))
	require.False(t, capability.Enabled(int(NavigatorCapabilityUploadFile)))
	// The set shared by every other share is untouched
	require.False(t, shareNavigatorCapability.Enabled(int(NavigatorCapabilityUpdateMetadata)))

	for _, key := range []string{"sys:shared_redirect", "sys:deleted_by", "customize:emoji", "customize:icon_color",
		"props:rating", "thumb:disabled", "tags:x", "Tag:x", "tag", "tag:" + strings.Repeat("x", 200)} {
		require.False(t, f.shareTagAllowed(n, append([]fs.MetadataPatch{{Key: key}}, tag...)), key)
	}
	require.False(t, f.shareTagAllowed(n, []fs.MetadataPatch{{Key: "tag:x", Private: true}}))

	n.share.Props = &types.ShareProps{AllowUpload: true, AllowManage: true}
	require.False(t, f.shareTagAllowed(n, tag), "uploads and manage don't include tags")
	n.share.Props = &types.ShareProps{AllowTags: true}
	n.singleFileShare = true
	require.False(t, f.shareTagAllowed(n, tag), "single file share")
	require.False(t, f.shareTagAllowed(NewMyNavigator(&ent.User{ID: 2}, nil, nil, nil, nil, nil), tag))
}

func TestShareUploadAllowedOtherNavigators(t *testing.T) {
	user := &ent.User{ID: 2}
	my := NewMyNavigator(user, nil, nil, nil, nil, nil)
	require.False(t, (&DBFS{}).shareUploadAllowed(my))
	require.False(t, (&DBFS{}).shareManageAllowed(my))
}

func TestAllEnabled(t *testing.T) {
	require.True(t, allEnabled(shareNavigatorCapability, nil))
	require.True(t, allEnabled(shareNavigatorCapability, []NavigatorCapability{NavigatorCapabilityListChildren}))
	require.False(t, allEnabled(shareNavigatorCapability, []NavigatorCapability{NavigatorCapabilityUploadFile}))
	require.True(t, allEnabled(shareUploadNavigatorCapability,
		[]NavigatorCapability{NavigatorCapabilityUploadFile, NavigatorCapabilityLockFile}))
}

package dbfs

import (
	"testing"

	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/inventory/types"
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

func TestShareUploadAllowedOtherNavigators(t *testing.T) {
	user := &ent.User{ID: 2}
	my := NewMyNavigator(user, nil, nil, nil, nil, nil)
	require.False(t, (&DBFS{}).shareUploadAllowed(my))
}

func TestAllEnabled(t *testing.T) {
	require.True(t, allEnabled(shareNavigatorCapability, nil))
	require.True(t, allEnabled(shareNavigatorCapability, []NavigatorCapability{NavigatorCapabilityListChildren}))
	require.False(t, allEnabled(shareNavigatorCapability, []NavigatorCapability{NavigatorCapabilityUploadFile}))
	require.True(t, allEnabled(shareUploadNavigatorCapability,
		[]NavigatorCapability{NavigatorCapabilityUploadFile, NavigatorCapabilityLockFile}))
}

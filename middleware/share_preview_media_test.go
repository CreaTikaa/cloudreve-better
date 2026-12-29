package middleware

import (
	"testing"

	"github.com/stretchr/testify/require"
)

func TestParsePreviewMediaPath(t *testing.T) {
	for path, want := range map[string]previewMediaRequest{
		"/s/abc/preview/image":         {shareID: "abc", kind: "image"},
		"/s/abc/pw1/preview/image":     {shareID: "abc", password: "pw1", kind: "image"},
		"/s/abc/preview/preview/image": {shareID: "abc", password: "preview", kind: "image"},
	} {
		got, ok := parsePreviewMediaPath(path)
		require.True(t, ok, path)
		require.Equal(t, want, got, path)
	}

	for _, path := range []string{
		"/s/abc", "/s/abc/pw1", "/s/abc/preview", "/s/abc/image", "/s/abc/preview/other", "/s/abc/preview/image/",
		"/s//preview/image", "/s/abc/a/b/preview/image", "/s/../preview/image", "/x/s/abc/preview/image",
	} {
		_, ok := parsePreviewMediaPath(path)
		require.False(t, ok, path)
	}
}

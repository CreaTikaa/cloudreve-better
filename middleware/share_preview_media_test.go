package middleware

import (
	"testing"

	"github.com/stretchr/testify/require"
)

func TestParsePreviewMediaPath(t *testing.T) {
	for path, want := range map[string]previewMediaRequest{
		"/s/abc/preview/image":         {shareID: "abc", kind: "image"},
		"/s/abc/preview/video":         {shareID: "abc", kind: "video"},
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

func TestVideoDimensions(t *testing.T) {
	for name, tt := range map[string]struct {
		metadata      map[string]string
		width, height int
	}{
		"video first": {map[string]string{"stream:stream_0_video_width": "1920", "stream:stream_0_video_height": "1080"}, 1920, 1080},
		"audio first": {map[string]string{"stream:stream_0_audio_codec": "aac", "stream:stream_1_video_width": "1280", "stream:stream_1_video_height": "720"}, 1280, 720},
		"no height":   {map[string]string{"stream:stream_0_video_width": "1920"}, 0, 0},
		"garbage":     {map[string]string{"stream:stream_0_video_width": "x", "stream:stream_0_video_height": "1080"}, 0, 0},
		"none":        {nil, 0, 0},
	} {
		width, height := videoDimensions(tt.metadata)
		require.Equal(t, [2]int{tt.width, tt.height}, [2]int{width, height}, name)
	}
}

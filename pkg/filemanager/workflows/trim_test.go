package workflows

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
)

func probeOf(t *testing.T, s string) *videoProbe {
	res := &videoProbe{}
	assert.NoError(t, json.Unmarshal([]byte(s), res))
	return res
}

func TestTrimBitRate(t *testing.T) {
	a := assert.New(t)
	h264 := `{"streams":[{"codec_type":"audio","codec_name":"aac","bit_rate":"128000"},{"codec_type":"video","codec_name":"h264","bit_rate":"8000000"}],"format":{"duration":"10","bit_rate":"8200000"}}`
	a.EqualValues(10_000_000, trimBitRate(probeOf(t, h264), 0))
	av1 := `{"streams":[{"codec_type":"video","codec_name":"av1"}],"format":{"duration":"10","bit_rate":"4000000"}}`
	a.EqualValues(10_000_000, trimBitRate(probeOf(t, av1), 0), "container's rate, doubled for a better codec")
	a.EqualValues(5_000_000, trimBitRate(probeOf(t, `{"streams":[{"codec_type":"video","codec_name":"h264"}],"format":{"duration":"10"}}`), 5_000_000), "from the size")
	a.EqualValues(1_000_000, trimBitRate(probeOf(t, `{"streams":[{"codec_type":"video","codec_name":"h264","bit_rate":"1000"}]}`), 0), "never unwatchable")
	a.Zero(trimBitRate(probeOf(t, `{"streams":[{"codec_type":"video"}]}`), 0))
}

func TestTrimArgs(t *testing.T) {
	p := probeOf(t, `{"streams":[{"codec_type":"video","codec_name":"h264"}]}`)
	args := strings.Join(trimArgs(p, "/in $(x).mp4", "/out.mp4", 1.25, 3.5, 0), "|")
	assert.Contains(t, args, "-ss|1.250|-i|/in $(x).mp4|-t|2.250|")
	assert.NotContains(t, args, "maxrate")
	assert.Contains(t, args, "-format_whitelist|"+trimDemuxers)
}

func TestNumberedName(t *testing.T) {
	assert.Equal(t, "a.b.mp4", numberedName("a.b.mp4", 1))
	assert.Equal(t, "a.b (2).mp4", numberedName("a.b.mp4", 2))
}

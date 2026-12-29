package workflows

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/cloudreve/Cloudreve/v4/application/dependency"
	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/ent/task"
	"github.com/cloudreve/Cloudreve/v4/inventory"
	"github.com/cloudreve/Cloudreve/v4/inventory/types"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/fs/dbfs"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/manager"
	"github.com/cloudreve/Cloudreve/v4/pkg/filemanager/manager/entitysource"
	"github.com/cloudreve/Cloudreve/v4/pkg/hashid"
	"github.com/cloudreve/Cloudreve/v4/pkg/logging"
	"github.com/cloudreve/Cloudreve/v4/pkg/queue"
	"github.com/cloudreve/Cloudreve/v4/pkg/serializer"
)

type (
	// TrimVideoTask makes a new video out of a part of another one, in the same folder.
	TrimVideoTask struct {
		*queue.DBTask

		l        logging.Logger
		state    *TrimVideoTaskState
		progress queue.Progresses
	}

	TrimVideoTaskPhase string

	TrimVideoTaskState struct {
		Uri string `json:"uri"`
		// Uri of the new video. Its name may get a number if it's taken.
		Dst      string             `json:"dst"`
		Start    float64            `json:"start"` // seconds
		End      float64            `json:"end"`
		TempPath string             `json:"temp_path,omitempty"`
		Phase    TrimVideoTaskPhase `json:"phase,omitempty"`
	}

	// videoProbe is the part of ffprobe's answer that matters here
	videoProbe struct {
		Streams []struct {
			Type    string `json:"codec_type"`
			Codec   string `json:"codec_name"`
			BitRate string `json:"bit_rate"`
		} `json:"streams"`
		Format struct {
			Duration string `json:"duration"`
			BitRate  string `json:"bit_rate"`
		} `json:"format"`
	}
)

const (
	TrimVideoTaskPhaseEncode TrimVideoTaskPhase = "encode"
	TrimVideoTaskPhaseUpload TrimVideoTaskPhase = "upload"

	ProgressTypeTrim = "trim"

	// TrimMinSeconds and TrimMaxSeconds bound the length of the new video
	TrimMinSeconds = 0.1
	TrimMaxSeconds = 10 * 60

	trimThreads        = "4"
	trimOutputFile     = "trimmed.mp4"
	trimMaxNameRetries = 100
	trimUrlTimeout     = 6 * time.Hour
	// Only real video containers. Playlists are left out on purpose: whatever its name says, a
	// file could otherwise make ffmpeg read other files of the server.
	trimDemuxers = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,flv,asf,mpegts,mpeg"
)

var (
	// TrimExts are the extensions of the videos that can be trimmed
	TrimExts = []string{"mp4", "m4v", "mov", "mkv", "webm", "avi", "flv", "wmv", "ts", "mpg", "mpeg"}

	// Encoding uses a good part of the processor: one at a time, the others wait
	trimSlot = make(chan struct{}, 1)
)

func init() {
	queue.RegisterResumableTaskFactory(queue.TrimVideoTaskType, NewTrimVideoTaskFromModel)
}

// NewTrimVideoTask creates a task that saves the part of src between start and end as dst.
func NewTrimVideoTask(ctx context.Context, src, dst string, start, end float64) (queue.Task, error) {
	stateBytes, err := json.Marshal(&TrimVideoTaskState{
		Uri:   src,
		Dst:   dst,
		Start: start,
		End:   end,
		Phase: TrimVideoTaskPhaseEncode,
	})
	if err != nil {
		return nil, fmt.Errorf("failed to marshal state: %w", err)
	}

	return &TrimVideoTask{
		DBTask: &queue.DBTask{
			Task: &ent.Task{
				Type:          queue.TrimVideoTaskType,
				CorrelationID: logging.CorrelationID(ctx),
				PrivateState:  string(stateBytes),
				PublicState:   &types.TaskPublicState{},
			},
			DirectOwner: inventory.UserFromContext(ctx),
		},
	}, nil
}

func NewTrimVideoTaskFromModel(task *ent.Task) queue.Task {
	return &TrimVideoTask{DBTask: &queue.DBTask{Task: task}}
}

func (m *TrimVideoTask) Do(ctx context.Context) (task.Status, error) {
	dep := dependency.FromContext(ctx)
	m.l = dep.Logger()

	state := &TrimVideoTaskState{}
	if err := json.Unmarshal([]byte(m.State()), state); err != nil {
		return task.StatusError, fmt.Errorf("failed to unmarshal state: %s (%w)", err, queue.CriticalErr)
	}
	m.Lock()
	if m.progress == nil {
		m.progress = make(queue.Progresses)
	}
	m.state = state
	m.Unlock()

	// Done in one go: between two iterations a task waits for the queue to look at it again
	next, err := task.StatusCompleted, error(nil)
	if m.state.Phase == TrimVideoTaskPhaseEncode {
		next, err = m.encode(ctx, dep)
	}
	if err == nil && m.state.Phase == TrimVideoTaskPhaseUpload {
		next, err = m.save(ctx, dep)
	}

	newState, marshalErr := json.Marshal(m.state)
	if marshalErr != nil {
		return task.StatusError, fmt.Errorf("failed to marshal state: %w", marshalErr)
	}
	m.Lock()
	m.Task.PrivateState = string(newState)
	m.Unlock()
	return next, err
}

func (m *TrimVideoTask) encode(ctx context.Context, dep dependency.Dep) (task.Status, error) {
	// Everything here is about the same source: trying again wouldn't help
	fail := func(msg string, err error) (task.Status, error) {
		if ctx.Err() != nil {
			// The server is stopping, the task goes on later
			return task.StatusError, fmt.Errorf("%s: %w", msg, ctx.Err())
		}
		return task.StatusError, fmt.Errorf("%s: %w (%w)", msg, err, queue.CriticalErr)
	}

	total := &queue.Progress{Total: 100}
	m.Lock()
	m.progress[ProgressTypeTrim] = total
	m.Unlock()

	select {
	case trimSlot <- struct{}{}:
		defer func() { <-trimSlot }()
	case <-ctx.Done():
		return fail("stopped while waiting", ctx.Err())
	}

	uri, err := fs.NewUriFromString(m.state.Uri)
	if err != nil {
		return fail("failed to parse source uri", err)
	}

	fm := manager.NewFileManager(dep, inventory.UserFromContext(ctx))
	defer fm.Recycle()
	file, err := fm.Get(ctx, uri, dbfs.WithFileEntities(), dbfs.WithRequiredCapabilities(dbfs.NavigatorCapabilityDownloadFile), dbfs.WithNotRoot())
	if err != nil {
		return fail("failed to get source file", err)
	}
	es, err := fm.GetEntitySource(ctx, file.PrimaryEntityID())
	if err != nil {
		return fail("failed to get source", err)
	}
	defer es.Close()

	input := ""
	if es.IsLocal() && !es.Entity().Encrypted() {
		input = es.LocalPath(ctx)
	} else {
		expire := time.Now().Add(trimUrlTimeout)
		src, err := es.Url(ctx, entitysource.WithContext(ctx), entitysource.WithExpire(&expire))
		if err != nil {
			return fail("failed to get source url", err)
		}
		input = src.Url
	}

	settings := dep.SettingProvider()
	probe, err := probeVideo(ctx, settings.MediaMetaFFProbePath(ctx), input)
	if err != nil {
		return fail("failed to read the video", err)
	}

	end := m.state.End
	if duration, _ := strconv.ParseFloat(probe.Format.Duration, 64); duration > 0 {
		end = math.Min(end, duration)
	}
	if end-m.state.Start < TrimMinSeconds {
		return fail("nothing to keep", fmt.Errorf("the selection is outside of the video"))
	}

	m.state.TempPath, err = prepareTempFolder(ctx, dep, m)
	if err != nil {
		return task.StatusError, fmt.Errorf("failed to prepare temp folder: %w", err)
	}
	args := trimArgs(probe, input, filepath.Join(m.state.TempPath, trimOutputFile), m.state.Start, end, file.Size())
	name := settings.FFMpegPath(ctx)
	if nice, err := exec.LookPath("nice"); err == nil {
		// Watching videos comes first
		args = append([]string{"-n", "10", name}, args...)
		name = nice
	}

	cmd := exec.CommandContext(ctx, name, args...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return fail("failed to start ffmpeg", err)
	}
	if err := cmd.Start(); err != nil {
		return fail("failed to start ffmpeg", err)
	}
	scanner := bufio.NewScanner(stdout)
	for scanner.Scan() {
		if us, ok := strings.CutPrefix(scanner.Text(), "out_time_us="); ok {
			if done, err := strconv.ParseFloat(us, 64); err == nil {
				percent := int64(done / 1e6 / (end - m.state.Start) * 100)
				atomic.StoreInt64(&total.Current, min(max(percent, 0), 100))
			}
		}
	}
	if err := cmd.Wait(); err != nil {
		msg := stderr.String()
		m.l.Warning("Failed to trim video: %s", msg)
		// The address of the source stays out of the message shown to the user
		return fail("failed to encode the video", errors.New(strings.ReplaceAll(lastLine(msg), input, file.Name())))
	}

	m.state.Phase = TrimVideoTaskPhaseUpload
	return task.StatusProcessing, nil
}

// save stores the new video next to the source, under the first name that is free.
func (m *TrimVideoTask) save(ctx context.Context, dep dependency.Dep) (task.Status, error) {
	dst, err := fs.NewUriFromString(m.state.Dst)
	if err != nil {
		return task.StatusError, fmt.Errorf("failed to parse dst uri: %s (%w)", err, queue.CriticalErr)
	}

	output, err := os.Open(filepath.Join(m.state.TempPath, trimOutputFile))
	if errors.Is(err, os.ErrNotExist) {
		// Stopped in between: temporary files are gone
		m.state.Phase = TrimVideoTaskPhaseEncode
		m.ResumeAfter(0)
		return task.StatusSuspending, nil
	}
	if err != nil {
		return task.StatusError, fmt.Errorf("failed to open the new video: %s (%w)", err, queue.CriticalErr)
	}
	defer output.Close()
	info, err := output.Stat()
	if err != nil {
		return task.StatusError, fmt.Errorf("failed to get file info: %w", err)
	}

	fm := manager.NewFileManager(dep, inventory.UserFromContext(ctx))
	defer fm.Recycle()

	// A missing folder would be created again
	if _, err := fm.Get(ctx, dst.DirUri(), dbfs.WithRequiredCapabilities(dbfs.NavigatorCapabilityUploadFile)); err != nil {
		return task.StatusError, fmt.Errorf("failed to get folder: %w (%w)", err, queue.CriticalErr)
	}

	for i := 1; i <= trimMaxNameRetries; i++ {
		uri := dst.DirUri().Join(numberedName(dst.Name(), i))
		if _, err := output.Seek(0, 0); err != nil {
			return task.StatusError, fmt.Errorf("failed to read the new video: %w", err)
		}
		_, err = fm.Update(ctx, &fs.UploadRequest{
			Props: &fs.UploadProps{
				Uri:      uri,
				Size:     info.Size(),
				ExpireAt: time.Now().Add(time.Hour),
			},
			File:   output,
			Seeker: output,
		}, fs.WithNoEntityType())
		if err == nil {
			m.state.Dst = uri.String()
			return task.StatusCompleted, nil
		}

		// Taken, or being taken by another upload
		var appErr serializer.AppError
		if !errors.As(err, &appErr) ||
			(appErr.ErrCode() != serializer.CodeObjectExist && appErr.ErrCode() != serializer.CodeLockConflict) {
			return task.StatusError, fmt.Errorf("failed to save the new video: %w (%w)", err, queue.CriticalErr)
		}
	}
	// Tried again later, in case the whole folder was locked
	return task.StatusError, fmt.Errorf("failed to save the new video: %w", err)
}

func (m *TrimVideoTask) Cleanup(ctx context.Context) error {
	if m.state != nil && m.state.TempPath != "" {
		return os.RemoveAll(m.state.TempPath)
	}
	return nil
}

func (m *TrimVideoTask) Progress(ctx context.Context) queue.Progresses {
	m.Lock()
	defer m.Unlock()
	res := make(queue.Progresses, len(m.progress))
	for k, v := range m.progress {
		res[k] = &queue.Progress{Total: v.Total, Current: atomic.LoadInt64(&v.Current), Identifier: v.Identifier}
	}
	return res
}

func (m *TrimVideoTask) Summarize(hasher hashid.Encoder) *queue.Summary {
	state := &TrimVideoTaskState{}
	if err := json.Unmarshal([]byte(m.State()), state); err != nil {
		return nil
	}

	return &queue.Summary{
		Phase: string(state.Phase),
		Props: map[string]any{
			SummaryKeySrc: state.Uri,
			SummaryKeyDst: state.Dst,
		},
	}
}

func probeVideo(ctx context.Context, ffprobe, input string) (*videoProbe, error) {
	cmd := exec.CommandContext(ctx, ffprobe, "-v", "error", "-format_whitelist", trimDemuxers,
		"-show_entries", "stream=codec_type,codec_name,bit_rate:format=duration,bit_rate", "-of", "json", input)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		return nil, fmt.Errorf("%w: %s", err, strings.ReplaceAll(lastLine(stderr.String()), input, "source"))
	}

	res := &videoProbe{}
	if err := json.Unmarshal(out, res); err != nil {
		return nil, err
	}
	for _, s := range res.Streams {
		if s.Type == "video" {
			return res, nil
		}
	}
	return nil, fmt.Errorf("no video in this file")
}

// trimArgs returns the arguments of ffmpeg. The video is encoded again, otherwise it could only
// start on some of its images, often seconds apart.
func trimArgs(probe *videoProbe, input, output string, start, end float64, size int64) []string {
	seconds := func(v float64) string { return strconv.FormatFloat(v, 'f', 3, 64) }

	args := []string{
		"-nostdin", "-hide_banner", "-v", "error", "-y", "-progress", "pipe:1",
		"-format_whitelist", trimDemuxers, "-threads", trimThreads,
		"-ss", seconds(start), "-i", input, "-t", seconds(end - start),
		// The image and every audio track, not the rest
		"-map", "0:V:0", "-map", "0:a?", "-map_chapters", "-1",
		// This format needs even sizes
		"-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2",
		"-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", trimThreads,
	}
	if limit := trimBitRate(probe, size); limit > 0 {
		args = append(args, "-maxrate", strconv.FormatInt(limit, 10), "-bufsize", strconv.FormatInt(limit*2, 10))
	}

	// Copied sound could only start with the images that come before the selection
	return append(args, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-f", "mp4", output)
}

// trimBitRate keeps the new video from being heavier than the source for the same length.
func trimBitRate(probe *videoProbe, size int64) int64 {
	rate, codec := int64(0), ""
	for _, s := range probe.Streams {
		if s.Type == "video" {
			codec = s.Codec
			rate, _ = strconv.ParseInt(s.BitRate, 10, 64)
			break
		}
	}
	if rate <= 0 {
		rate, _ = strconv.ParseInt(probe.Format.BitRate, 10, 64)
	}
	if duration, _ := strconv.ParseFloat(probe.Format.Duration, 64); rate <= 0 && duration > 0 {
		rate = int64(float64(size) * 8 / duration)
	}
	if rate <= 0 {
		return 0
	}

	if slices.Contains([]string{"hevc", "av1", "vp9"}, codec) {
		// They need about half as much for the same quality
		rate *= 2
	}
	return max(rate*5/4, 1_000_000)
}

// numberedName returns the i-th name to try: "a.mp4", "a (2).mp4", "a (3).mp4"...
func numberedName(name string, i int) string {
	if i <= 1 {
		return name
	}
	ext := filepath.Ext(name)
	return fmt.Sprintf("%s (%d)%s", strings.TrimSuffix(name, ext), i, ext)
}

func lastLine(s string) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	return lines[len(lines)-1]
}

package eventhub

import (
	"context"
	"errors"
	"sync"
	"time"

	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/inventory"
)

// EventTypeChanged is the only event sent to live subscribers: something changed in the folder.
const EventTypeChanged = "changed"

// liveSubscriber is an open web page showing a folder. Unlike subscriber (the desktop client),
// it exists only while the page is connected: nothing is kept or saved for later. It only
// learns that the folder changed, never what changed, and lists the folder again by itself.
type liveSubscriber struct {
	id    string
	owner *ent.User
	delay time.Duration

	mu     sync.Mutex
	ch     chan *Event
	timer  *time.Timer
	closed bool
}

func newLiveSubscriber(ctx context.Context, id string, delay time.Duration) (*liveSubscriber, error) {
	user := inventory.UserFromContext(ctx)
	if user == nil || inventory.IsAnonymousUser(user) {
		return nil, errors.New("user not found")
	}

	// One waiting event is enough, as they are all the same
	return &liveSubscriber{id: id, owner: user, delay: delay, ch: make(chan *Event, 1)}, nil
}

func (s *liveSubscriber) ID() string      { return s.id }
func (s *liveSubscriber) Ch() chan *Event { return s.ch }
func (s *liveSubscriber) Live() bool      { return true }

// Publish groups the events of the next moments in one. The timer isn't restarted by later
// events, so that a long series of uploads still shows up regularly.
func (s *liveSubscriber) Publish(Event) {
	s.mu.Lock()
	defer s.mu.Unlock()

	if !s.closed && s.timer == nil {
		s.timer = time.AfterFunc(s.delay, s.flush)
	}
}

func (s *liveSubscriber) flush() {
	s.mu.Lock()
	defer s.mu.Unlock()

	s.timer = nil
	if s.closed {
		return
	}
	select {
	case s.ch <- &Event{Type: EventTypeChanged}:
	default:
	}
}

func (s *liveSubscriber) close() {
	s.mu.Lock()
	defer s.mu.Unlock()

	if s.closed {
		return
	}
	s.closed = true
	s.stopLocked()
	close(s.ch)
}

// Stop drops the event being prepared, if any.
func (s *liveSubscriber) Stop() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.stopLocked()
}

func (s *liveSubscriber) stopLocked() {
	if s.timer != nil {
		s.timer.Stop()
		s.timer = nil
	}
}

func (s *liveSubscriber) Buffer() []*Event                         { return nil }
func (s *liveSubscriber) Owner(context.Context) (*ent.User, error) { return s.owner, nil }
func (s *liveSubscriber) OfflineSince() time.Time                  { return time.Time{} }

func (s *liveSubscriber) Online() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return !s.closed
}

// SubscribeLive registers an open page for a folder. The returned function removes it.
func (e *eventHub) SubscribeLive(ctx context.Context, topic int, id string) (<-chan *Event, func(), error) {
	sub, err := newLiveSubscriber(ctx, id, e.settings.EventHubDebounceDelay(ctx))
	if err != nil {
		return nil, nil, err
	}

	e.mu.Lock()
	defer e.mu.Unlock()
	if e.closed {
		return nil, nil, ErrEventHubClosed
	}

	if e.live[topic] == nil {
		e.live[topic] = make(map[*liveSubscriber]struct{})
	}
	e.live[topic][sub] = struct{}{}

	return sub.ch, func() {
		e.mu.Lock()
		delete(e.live[topic], sub)
		if len(e.live[topic]) == 0 {
			delete(e.live, topic)
		}
		e.mu.Unlock()
		sub.close()
	}, nil
}

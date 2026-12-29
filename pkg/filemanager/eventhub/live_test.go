package eventhub

import (
	"context"
	"testing"
	"time"

	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/inventory"
	"github.com/cloudreve/Cloudreve/v4/pkg/setting"
	"github.com/stretchr/testify/require"
)

type liveTestSettings struct{ setting.Provider }

func (liveTestSettings) EventHubDebounceDelay(context.Context) time.Duration {
	return 50 * time.Millisecond
}

func newLiveTestHub() *eventHub {
	return &eventHub{
		topics:   make(map[int]map[string]*subscriber),
		live:     make(map[int]map[*liveSubscriber]struct{}),
		settings: liveTestSettings{},
		closeCh:  make(chan struct{}),
	}
}

func TestLiveSubscriber(t *testing.T) {
	hub := newLiveTestHub()
	ctx := context.WithValue(context.Background(), inventory.UserCtx{}, &ent.User{ID: 1})

	_, _, err := hub.SubscribeLive(context.Background(), 7, "a")
	require.Error(t, err, "logged-in users only")

	ch, unsubscribe, err := hub.SubscribeLive(ctx, 7, "a")
	require.NoError(t, err)
	// Same page, reconnecting before the server noticed that it left
	ch2, unsubscribe2, err := hub.SubscribeLive(ctx, 7, "a")
	require.NoError(t, err)
	require.Len(t, hub.GetSubscribers(ctx, 7), 2)
	require.Empty(t, hub.GetSubscribers(ctx, 8))

	unsubscribe()
	_, open := <-ch
	require.False(t, open)
	subs := hub.GetSubscribers(ctx, 7)
	require.Len(t, subs, 1, "the new connection stays")
	require.True(t, subs[0].Live())

	// A steady flow of events isn't postponed forever, and says nothing about the files
	stop := time.After(400 * time.Millisecond)
	received := 0
	for done := false; !done; {
		select {
		case evt := <-ch2:
			require.Equal(t, Event{Type: EventTypeChanged}, *evt)
			received++
		case <-stop:
			done = true
		case <-time.After(5 * time.Millisecond):
			subs[0].Publish(Event{Type: EventTypeCreate, FileID: "secret", From: "/secret.txt"})
		}
	}
	require.GreaterOrEqual(t, received, 2)
	require.LessOrEqual(t, received, 9)

	// Nothing is left after leaving, and late events are harmless
	unsubscribe2()
	unsubscribe2()
	subs[0].Publish(Event{Type: EventTypeCreate})
	require.Empty(t, hub.GetSubscribers(ctx, 7))
	require.Empty(t, hub.live)
	require.Empty(t, hub.topics)

	ch3, unsubscribe3, err := hub.SubscribeLive(ctx, 7, "a")
	require.NoError(t, err)
	hub.Close()
	_, open = <-ch3
	require.False(t, open, "closed with the server")
	unsubscribe3()
	_, _, err = hub.SubscribeLive(ctx, 7, "a")
	require.ErrorIs(t, err, ErrEventHubClosed)
}

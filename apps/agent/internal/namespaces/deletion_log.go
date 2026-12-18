// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"
	"sort"
	"sync"
	"time"

	"github.com/silogen/agent/internal/messaging"
)

// DeletionLog remembers project namespaces across a controller-manager rebuild.
// The rebuild stops the namespace controller and drops its queue, and a namespace
// that is already gone cannot be listed again, so a deletion the rebuild interrupted
// has to be replayed from here.
type DeletionLog struct {
	mu   sync.Mutex
	seen map[string]struct{}
	owed map[string]struct{}
	// gen is the generation of the latest observation of a name. An acknowledgement carries
	// the generation it published, and does nothing when a newer observation has replaced it.
	gen map[string]uint64
	seq uint64
}

// NewDeletionLog records nothing yet.
func NewDeletionLog() *DeletionLog {
	return &DeletionLog{
		seen: map[string]struct{}{},
		owed: map[string]struct{}{},
		gen:  map[string]uint64{},
	}
}

func (d *DeletionLog) bump(name string) {
	d.seq++
	d.gen[name] = d.seq
}

// Seen records a project namespace that exists. A live namespace no longer needs
// the deletion notice a previous generation may have owed for the name.
func (d *DeletionLog) Seen(name string) {
	if d == nil || name == "" {
		return
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	d.bump(name)
	d.seen[name] = struct{}{}
	delete(d.owed, name)
}

// Generation returns the latest observation of name, or 0 when it has not been observed.
// A caller captures it before publishing and passes it back to Ack or Fail, so a namespace
// that is recreated in between is left recorded.
func (d *DeletionLog) Generation(name string) uint64 {
	if d == nil || name == "" {
		return 0
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.gen[name]
}

// Fail records a deletion notice that did not publish, so a later generation can retry it.
// gen is the Generation captured before the attempt. A newer observation is left alone.
func (d *DeletionLog) Fail(name string, gen uint64) {
	if d == nil || name == "" {
		return
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.gen[name] != gen {
		return
	}
	d.owed[name] = struct{}{}
	delete(d.seen, name)
}

// Ack records a deletion notice that did publish, when gen is still the latest observation.
// A namespace recreated while the notice was in flight has a newer generation, and this
// leaves that observation in place.
func (d *DeletionLog) Ack(name string, gen uint64) {
	if d == nil || name == "" {
		return
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.gen[name] != gen {
		return
	}
	delete(d.owed, name)
	delete(d.seen, name)
}

// Observe compares the project namespaces that exist now with the ones already
// seen. A name that disappeared is owed a deletion notice. A name that exists
// again is no longer owed one: its reconciler publishes the live status.
func (d *DeletionLog) Observe(existing []string) {
	if d == nil {
		return
	}
	current := make(map[string]struct{}, len(existing))
	for _, name := range existing {
		current[name] = struct{}{}
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	for name := range current {
		// A name that was owed or unseen gets a new generation, so an acknowledgement of the
		// older disappearance cannot erase the fact that it exists again.
		if _, seen := d.seen[name]; !seen {
			d.bump(name)
		}
		d.seen[name] = struct{}{}
		delete(d.owed, name)
	}
	for name := range d.seen {
		if _, ok := current[name]; !ok {
			d.owed[name] = struct{}{}
			delete(d.seen, name)
		}
	}
}

// owedNotice is a deletion notice and the observation generation it was read at.
type owedNotice struct {
	name string
	gen  uint64
}

func (d *DeletionLog) owedNotices() []owedNotice {
	if d == nil {
		return nil
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	notices := make([]owedNotice, 0, len(d.owed))
	for name := range d.owed {
		notices = append(notices, owedNotice{name: name, gen: d.gen[name]})
	}
	sort.Slice(notices, func(i, j int) bool { return notices[i].name < notices[j].name })
	return notices
}

// PublishDeletionNotices publishes every owed deletion notice. A name that
// publishes is acknowledged at the generation that was owed; a name that fails stays owed.
func PublishDeletionNotices(ctx context.Context, publisher messaging.MessagePublisher, log *DeletionLog) error {
	var errs []error
	for _, notice := range log.owedNotices() {
		if err := handleDeleted(ctx, publisher, notice.name); err != nil {
			errs = append(errs, err)
			continue
		}
		log.Ack(notice.name, notice.gen)
	}
	return errors.Join(errs...)
}

// RetryDeletionNotices publishes owed deletion notices every interval until ctx ends. It runs
// beside the controller manager rather than before it, so a broker outage cannot keep the
// manager, and the health endpoint it serves, from starting.
func RetryDeletionNotices(
	ctx context.Context, publisher messaging.MessagePublisher, log *DeletionLog,
	interval time.Duration, onError func(error),
) {
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		if err := PublishDeletionNotices(ctx, publisher, log); err != nil {
			onError(err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

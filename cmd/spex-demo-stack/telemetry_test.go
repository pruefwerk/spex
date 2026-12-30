package main

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
)

type pendingToken struct{ mqtt.Token }

func (pendingToken) Done() <-chan struct{} { return nil }

func TestTelemetryStartupFailureCancelsPendingSubscription(t *testing.T) {
	t.Setenv("GRAPHQL_ADDRESS", "127.0.0.1:65536")
	t.Setenv("REDPANDA_BROKERS", "127.0.0.1:9092")
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	stopped := false
	err := runTogether(ctx, func(ctx context.Context) error {
		err := waitMQTT(ctx, "subscribe", pendingToken{})
		stopped = true
		return err
	}, runGraphQL)
	if !stopped || ctx.Err() != nil || !errors.Is(err, context.Canceled) || !strings.Contains(err.Error(), "graphql: listen tcp") {
		t.Fatalf("unexpected startup result: %v, stopped=%t", err, stopped)
	}
}

func TestTelemetryIngestExitStopsGraphQL(t *testing.T) {
	failure := errors.New("subscription refused")
	for _, cause := range []error{failure, nil} {
		ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
		stopped := false
		err := runTogether(ctx, func(context.Context) error { return cause }, func(ctx context.Context) error {
			<-ctx.Done()
			stopped = true
			return nil
		})
		cancel()
		if !stopped || err == nil || !strings.Contains(err.Error(), "ingest:") ||
			(cause == nil && !strings.Contains(err.Error(), "unexpected exit")) ||
			(cause != nil && !errors.Is(err, cause)) {
			t.Fatalf("unexpected exit result: %v, stopped=%t", err, stopped)
		}
	}
}

func TestTelemetryParentCancellationJoinsBothServices(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	started, stopped := make(chan struct{}, 2), make(chan struct{}, 2)
	run := func(ctx context.Context) error {
		started <- struct{}{}
		<-ctx.Done()
		stopped <- struct{}{}
		return nil
	}
	go func() {
		<-started
		<-started
		cancel()
	}()
	if err := runTogether(ctx, run, run); err != nil || ctx.Err() != context.Canceled || len(stopped) != 2 {
		t.Fatalf("unexpected shutdown: %v, parent=%v, stopped=%d", err, ctx.Err(), len(stopped))
	}
}

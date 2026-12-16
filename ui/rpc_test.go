package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"
	"testing"
	"time"
)

// TestHelperProcess is not a real test: when WECHATAUTO_RPC_FAKE=1 it acts as a
// tiny JSON-RPC sidecar for the client tests.
func TestHelperProcess(t *testing.T) {
	if os.Getenv("WECHATAUTO_RPC_FAKE") != "1" {
		return
	}
	enc := json.NewEncoder(os.Stdout)
	reader := bufio.NewReaderSize(os.Stdin, 64*1024)
	write := func(v any) {
		if err := enc.Encode(v); err != nil {
			os.Exit(2)
		}
	}
	for {
		line, err := reader.ReadBytes('\n')
		if len(line) == 0 && err != nil {
			os.Exit(0)
		}
		var req struct {
			ID     json.RawMessage `json:"id"`
			Method string          `json:"method"`
			Params json.RawMessage `json:"params"`
		}
		if jerr := json.Unmarshal(line, &req); jerr != nil {
			continue
		}
		switch req.Method {
		case "ping":
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": map[string]any{"pong": true}})
		case "echo":
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": req.Params})
		case "fail":
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "error": map[string]any{
				"code": -32001, "message": "boom", "data": map[string]any{"why": "test"},
			}})
		case "notify":
			write(map[string]any{"jsonrpc": "2.0", "method": "event", "params": map[string]any{
				"type": "keys.progress", "data": map[string]any{"line": "step 1"},
			}})
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": map[string]any{"ok": true}})
		case "burst":
			for i := range 5 {
				write(map[string]any{"jsonrpc": "2.0", "method": "event", "params": map[string]any{
					"type": "export.progress", "data": map[string]any{"done": i},
				}})
			}
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": map[string]any{"ok": true}})
		case "slow":
			var p struct {
				MS int `json:"ms"`
			}
			_ = json.Unmarshal(req.Params, &p)
			time.Sleep(time.Duration(p.MS) * time.Millisecond)
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": map[string]any{"slept": p.MS}})
		case "crash":
			os.Exit(3)
		case "huge":
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": map[string]any{
				"blob": strings.Repeat("x", 200*1024),
			}})
		case "noise":
			fmt.Fprintln(os.Stdout, "not json at all")
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": map[string]any{"ok": true}})
		case "idstring":
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": "ok"})
		default:
			write(map[string]any{"jsonrpc": "2.0", "id": req.ID, "error": map[string]any{
				"code": -32601, "message": "method not found",
			}})
		}
		if err != nil {
			os.Exit(0)
		}
	}
}

func fakeConfig() ProcessConfig {
	return ProcessConfig{
		Command: []string{os.Args[0], "-test.run=^TestHelperProcess$"},
		Env:     append(os.Environ(), "WECHATAUTO_RPC_FAKE=1"),
	}
}

func startFake(t *testing.T) *Client {
	t.Helper()
	c := NewClient()
	if err := c.Start(context.Background(), fakeConfig()); err != nil {
		t.Fatalf("start fake sidecar: %v", err)
	}
	t.Cleanup(c.Close)
	return c
}

func TestClientPingAndConcurrentCalls(t *testing.T) {
	c := startFake(t)
	ctx := context.Background()

	raw, err := c.Call(ctx, "ping", nil)
	if err != nil {
		t.Fatalf("ping: %v", err)
	}
	obj := decodeObject(raw)
	if pong, _ := boolField(obj, "pong"); !pong {
		t.Fatalf("ping result = %s, want pong", raw)
	}

	const n = 24
	var wg sync.WaitGroup
	errs := make(chan error, n)
	for i := range n {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			want := fmt.Sprintf("value-%d", i)
			res, err := c.Call(ctx, "echo", map[string]any{"v": want, "i": i})
			if err != nil {
				errs <- fmt.Errorf("call %d: %w", i, err)
				return
			}
			got := decodeObject(res)
			if s := strField(got, "v"); s != want {
				errs <- fmt.Errorf("call %d: got %q want %q", i, s, want)
			}
			if gotI := intField(got, "i"); int(gotI) != i {
				errs <- fmt.Errorf("call %d: got i=%d", i, gotI)
			}
		}(i)
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		t.Error(err)
	}
}

func TestClientErrorResponse(t *testing.T) {
	c := startFake(t)
	_, err := c.Call(context.Background(), "fail", map[string]any{})
	if err == nil {
		t.Fatal("expected error")
	}
	var rpcErr *RPCError
	if !errors.As(err, &rpcErr) {
		t.Fatalf("error type = %T (%v), want *RPCError", err, err)
	}
	if rpcErr.Code != -32001 || rpcErr.Message != "boom" {
		t.Fatalf("rpc error = %+v", rpcErr)
	}
	if !strings.Contains(string(rpcErr.Data), `"why":"test"`) {
		t.Fatalf("rpc error data = %s", rpcErr.Data)
	}

	_, err = c.Call(context.Background(), "nope", nil)
	if !errors.As(err, &rpcErr) || rpcErr.Code != -32601 {
		t.Fatalf("unknown method error = %v", err)
	}
}

func TestClientNotifications(t *testing.T) {
	c := NewClient()
	events := make(chan Event, 16)
	c.SetEventHandler(func(ev Event) {
		events <- ev
	})
	if err := c.Start(context.Background(), fakeConfig()); err != nil {
		t.Fatalf("start: %v", err)
	}
	t.Cleanup(c.Close)

	if _, err := c.Call(context.Background(), "notify", nil); err != nil {
		t.Fatalf("notify: %v", err)
	}
	select {
	case ev := <-events:
		if ev.Type != "keys.progress" {
			t.Fatalf("event type = %q", ev.Type)
		}
		data := decodeObject(ev.Data)
		if got := strField(data, "line"); got != "step 1" {
			t.Fatalf("event data line = %q", got)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for notification")
	}

	if _, err := c.Call(context.Background(), "burst", nil); err != nil {
		t.Fatalf("burst: %v", err)
	}
	for i := range 5 {
		select {
		case ev := <-events:
			if ev.Type != "export.progress" {
				t.Fatalf("burst event %d type = %q", i, ev.Type)
			}
			data := decodeObject(ev.Data)
			if got := intField(data, "done"); int(got) != i {
				t.Fatalf("burst event %d done = %d", i, got)
			}
		case <-time.After(2 * time.Second):
			t.Fatalf("timed out waiting for burst event %d", i)
		}
	}
}

func TestClientHugeLine(t *testing.T) {
	c := startFake(t)
	raw, err := c.Call(context.Background(), "huge", nil)
	if err != nil {
		t.Fatalf("huge: %v", err)
	}
	obj := decodeObject(raw)
	if got := len(strField(obj, "blob")); got != 200*1024 {
		t.Fatalf("blob length = %d, want %d", got, 200*1024)
	}
}

func TestClientContextCancelKeepsConnection(t *testing.T) {
	c := startFake(t)
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
	defer cancel()
	if _, err := c.Call(ctx, "slow", map[string]any{"ms": 2000}); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("slow call error = %v, want deadline exceeded", err)
	}
	if !c.Running() {
		t.Fatal("client stopped after a cancelled call")
	}
	// A cancelled id must not poison later requests.
	raw, err := c.Call(context.Background(), "ping", nil)
	if err != nil {
		t.Fatalf("ping after cancel: %v", err)
	}
	if pong, _ := boolField(decodeObject(raw), "pong"); !pong {
		t.Fatalf("ping after cancel = %s", raw)
	}
}

func TestClientCrashAndReconnect(t *testing.T) {
	c := startFake(t)
	_, err := c.Call(context.Background(), "crash", nil)
	if err == nil {
		t.Fatal("expected crash error")
	}
	var rpcErr *RPCError
	if !errors.Is(err, ErrDisconnected) && !errors.As(err, &rpcErr) {
		t.Fatalf("crash error = %v, want disconnect or rpc error", err)
	}
	if c.Running() {
		t.Fatal("client still reports running after process exit")
	}
	if _, err := c.Call(context.Background(), "ping", nil); !errors.Is(err, ErrNotRunning) {
		t.Fatalf("call after crash = %v, want ErrNotRunning", err)
	}
	if err := c.EnsureStarted(context.Background()); err != nil {
		t.Fatalf("EnsureStarted: %v", err)
	}
	raw, err := c.Call(context.Background(), "ping", nil)
	if err != nil {
		t.Fatalf("ping after reconnect: %v", err)
	}
	if pong, _ := boolField(decodeObject(raw), "pong"); !pong {
		t.Fatalf("ping after reconnect = %s", raw)
	}
}

func TestClientCloseUnblocksPending(t *testing.T) {
	c := startFake(t)
	done := make(chan error, 1)
	go func() {
		_, err := c.Call(context.Background(), "slow", map[string]any{"ms": 5000})
		done <- err
	}()
	time.Sleep(60 * time.Millisecond)
	start := time.Now()
	c.Close()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("pending call succeeded after close")
		}
	case <-time.After(3 * time.Second):
		t.Fatal("pending call did not unblock on Close")
	}
	if time.Since(start) > 3*time.Second {
		t.Fatalf("Close took %v", time.Since(start))
	}
	if c.Running() {
		t.Fatal("client running after Close")
	}
	// Close is idempotent.
	c.Close()
}

func TestClientStrayStdoutLineIgnored(t *testing.T) {
	c := startFake(t)
	raw, err := c.Call(context.Background(), "noise", nil)
	if err != nil {
		t.Fatalf("noise: %v", err)
	}
	if ok, _ := boolField(decodeObject(raw), "ok"); !ok {
		t.Fatalf("noise result = %s", raw)
	}
	found := false
	for _, line := range c.StderrTail(10) {
		if strings.Contains(line, "not json at all") {
			found = true
		}
	}
	if !found {
		t.Fatalf("stray stdout line not retained: %v", c.StderrTail(10))
	}
	if _, err := c.Call(context.Background(), "ping", nil); err != nil {
		t.Fatalf("ping after noise: %v", err)
	}
}

func TestClientStartFailure(t *testing.T) {
	c := NewClient()
	err := c.Start(context.Background(), ProcessConfig{Command: []string{"/nonexistent/wechatauto-sidecar"}})
	if err == nil {
		c.Close()
		t.Fatal("expected start failure")
	}
	if c.Running() {
		t.Fatal("client reports running after failed start")
	}
	if _, err := c.Call(context.Background(), "ping", nil); !errors.Is(err, ErrNotRunning) {
		t.Fatalf("call after failed start = %v, want ErrNotRunning", err)
	}
	if err := c.EnsureStarted(context.Background()); err == nil {
		t.Fatal("EnsureStarted without config should fail")
	}
}

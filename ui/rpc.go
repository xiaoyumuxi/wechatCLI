package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"strings"
	"sync"
	"time"
)

// ErrNotRunning is returned when a call is made before the sidecar started.
var ErrNotRunning = errors.New("rpc: sidecar not running")

// ErrDisconnected is returned when the sidecar exits while a call is waiting.
var ErrDisconnected = errors.New("rpc: sidecar disconnected")

// RPCError is a JSON-RPC error object returned by the sidecar.
type RPCError struct {
	Code    int             `json:"code"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data,omitempty"`
}

func (e *RPCError) Error() string {
	if len(e.Data) > 0 && string(e.Data) != "null" {
		return fmt.Sprintf("rpc error %d: %s (%s)", e.Code, e.Message, string(e.Data))
	}
	return fmt.Sprintf("rpc error %d: %s", e.Code, e.Message)
}

// Event is a JSON-RPC notification from the sidecar.
type Event struct {
	Type string
	Data json.RawMessage
}

// ProcessConfig describes how to launch the sidecar process.
type ProcessConfig struct {
	Command []string
	Dir     string
	Env     []string
}

type responseEnvelope struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  json.RawMessage `json:"result"`
	Error   *RPCError       `json:"error"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params"`
}

type eventParams struct {
	Type string          `json:"type"`
	Data json.RawMessage `json:"data"`
}

// ringLog keeps the last n lines of sidecar stderr for error surfaces.
type ringLog struct {
	mu    sync.Mutex
	max   int
	lines []string
}

func (r *ringLog) add(line string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.max <= 0 {
		r.max = 40
	}
	line = strings.TrimRight(line, "\r\n")
	if line == "" {
		return
	}
	r.lines = append(r.lines, line)
	if len(r.lines) > r.max {
		r.lines = r.lines[len(r.lines)-r.max:]
	}
}

func (r *ringLog) tail(n int) []string {
	r.mu.Lock()
	defer r.mu.Unlock()
	if n <= 0 || n > len(r.lines) {
		n = len(r.lines)
	}
	out := make([]string, n)
	copy(out, r.lines[len(r.lines)-n:])
	return out
}

func (r *ringLog) last() string {
	lines := r.tail(1)
	if len(lines) == 0 {
		return ""
	}
	return lines[0]
}

// Client is a newline-delimited JSON-RPC 2.0 client for the Python sidecar.
// It is safe for concurrent calls from many goroutines.
type Client struct {
	cfg ProcessConfig

	startMu sync.Mutex // serializes Start / EnsureStarted / Close
	writeMu sync.Mutex // serializes writes to stdin

	mu         sync.Mutex
	cmd        *exec.Cmd
	stdin      io.WriteCloser
	pending    map[int64]chan responseEnvelope
	nextID     int64
	done       chan struct{}
	doneClosed bool
	running    bool
	closing    bool
	lastErr    string

	stderr   ringLog
	eventMu  sync.RWMutex
	onEvent  func(Event)
	eventCh  chan Event
	stopOnce sync.Once
}

// NewClient returns a client with no process started.
func NewClient() *Client {
	return &Client{
		pending: make(map[int64]chan responseEnvelope),
		stderr:  ringLog{max: 40},
		eventCh: make(chan Event, 64),
	}
}

// SetEventHandler registers a callback for notifications. The callback runs on
// the client's event goroutine and must not block or touch UI state directly.
func (c *Client) SetEventHandler(fn func(Event)) {
	c.eventMu.Lock()
	c.onEvent = fn
	c.eventMu.Unlock()
	if fn != nil {
		c.startEventLoop()
	}
}

// Start launches cfg.Command and begins reading responses. Any previously
// running process is stopped first.
func (c *Client) Start(ctx context.Context, cfg ProcessConfig) error {
	c.startMu.Lock()
	defer c.startMu.Unlock()
	c.stopLocked()
	return c.startLocked(cfg)
}

// EnsureStarted starts the process with the last configuration when it is not
// running, and is a no-op while connected.
func (c *Client) EnsureStarted(ctx context.Context) error {
	c.startMu.Lock()
	defer c.startMu.Unlock()
	if c.Running() {
		return nil
	}
	if len(c.cfg.Command) == 0 {
		return errors.New("rpc: no sidecar command configured")
	}
	return c.startLocked(c.cfg)
}

func (c *Client) startLocked(cfg ProcessConfig) error {
	if len(cfg.Command) == 0 {
		return errors.New("rpc: empty sidecar command")
	}
	cmd := exec.Command(cfg.Command[0], cfg.Command[1:]...)
	cmd.Dir = cfg.Dir
	if len(cfg.Env) > 0 {
		cmd.Env = cfg.Env
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return fmt.Errorf("rpc: stdin pipe: %w", err)
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return fmt.Errorf("rpc: stdout pipe: %w", err)
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		return fmt.Errorf("rpc: stderr pipe: %w", err)
	}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("rpc: start sidecar: %w", err)
	}

	done := make(chan struct{})
	c.mu.Lock()
	c.cfg = cfg
	c.cmd = cmd
	c.stdin = stdin
	c.done = done
	c.doneClosed = false
	c.running = true
	c.closing = false
	c.lastErr = ""
	c.nextID = 0
	c.pending = make(map[int64]chan responseEnvelope)
	c.mu.Unlock()

	readDone := make(chan struct{})
	go c.readLoop(stdout, done, readDone)
	go c.waitLoop(cmd, done, readDone)
	go c.drainStderr(stderr)
	return nil
}

// Running reports whether the sidecar process is believed to be alive.
func (c *Client) Running() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.running
}

// LastError returns the last disconnect/start error, if any.
func (c *Client) LastError() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.lastErr
}

// StderrTail returns up to n recent stderr lines from the sidecar.
func (c *Client) StderrTail(n int) []string { return c.stderr.tail(n) }

// Call sends one request and waits for its response or context cancellation.
func (c *Client) Call(ctx context.Context, method string, params any) (json.RawMessage, error) {
	var rawParams json.RawMessage
	if params != nil {
		b, err := json.Marshal(params)
		if err != nil {
			return nil, fmt.Errorf("rpc: marshal params: %w", err)
		}
		rawParams = b
	}

	c.mu.Lock()
	if !c.running || c.stdin == nil || c.done == nil {
		err := ErrNotRunning
		if c.lastErr != "" {
			err = fmt.Errorf("%w: %s", ErrNotRunning, c.lastErr)
		}
		c.mu.Unlock()
		return nil, err
	}
	c.nextID++
	id := c.nextID
	ch := make(chan responseEnvelope, 1)
	c.pending[id] = ch
	stdin := c.stdin
	done := c.done
	c.mu.Unlock()

	req := struct {
		JSONRPC string          `json:"jsonrpc"`
		ID      int64           `json:"id"`
		Method  string          `json:"method"`
		Params  json.RawMessage `json:"params,omitempty"`
	}{JSONRPC: "2.0", ID: id, Method: method, Params: rawParams}
	line, err := json.Marshal(req)
	if err != nil {
		c.removePending(id)
		return nil, fmt.Errorf("rpc: marshal request: %w", err)
	}
	line = append(line, '\n')

	c.writeMu.Lock()
	_, werr := stdin.Write(line)
	c.writeMu.Unlock()
	if werr != nil {
		c.removePending(id)
		return nil, fmt.Errorf("rpc: write request: %w", werr)
	}

	select {
	case resp := <-ch:
		return decodeResponse(resp)
	case <-ctx.Done():
		c.removePending(id)
		return nil, ctx.Err()
	case <-done:
		// A response may have arrived just before the disconnect was observed.
		select {
		case resp := <-ch:
			return decodeResponse(resp)
		default:
		}
		if msg := c.LastError(); msg != "" {
			return nil, fmt.Errorf("%w: %s", ErrDisconnected, msg)
		}
		return nil, ErrDisconnected
	}
}

func decodeResponse(resp responseEnvelope) (json.RawMessage, error) {
	if resp.Error != nil {
		return nil, resp.Error
	}
	if len(resp.Result) == 0 {
		return json.RawMessage("null"), nil
	}
	return resp.Result, nil
}

func (c *Client) removePending(id int64) {
	c.mu.Lock()
	delete(c.pending, id)
	c.mu.Unlock()
}

// shutdown fails every pending call and marks the process gone. It is safe to
// call multiple times and from any goroutine.
func (c *Client) shutdown(reason string) {
	c.mu.Lock()
	if c.doneClosed {
		c.mu.Unlock()
		return
	}
	c.doneClosed = true
	c.running = false
	c.lastErr = reason
	if c.done != nil {
		close(c.done)
	}
	pending := c.pending
	c.pending = make(map[int64]chan responseEnvelope)
	c.stdin = nil
	c.cmd = nil
	c.mu.Unlock()

	err := &RPCError{Code: -32000, Message: reason}
	for _, ch := range pending {
		select {
		case ch <- responseEnvelope{Error: err}:
		default:
		}
	}
}

func (c *Client) readLoop(stdout io.Reader, done chan struct{}, readDone chan struct{}) {
	defer close(readDone)
	reader := bufio.NewReaderSize(stdout, 64*1024)
	for {
		line, err := reader.ReadBytes('\n')
		if len(line) > 0 {
			c.handleLine(line)
		}
		if err != nil {
			if errors.Is(err, io.EOF) {
				c.shutdown("sidecar closed stdout")
			} else {
				c.shutdown(fmt.Sprintf("sidecar read: %v", err))
			}
			return
		}
	}
}

func (c *Client) handleLine(line []byte) {
	trimmed := strings.TrimSpace(string(line))
	if trimmed == "" {
		return
	}
	var env responseEnvelope
	if err := json.Unmarshal([]byte(trimmed), &env); err != nil {
		// A sidecar that prints a stray non-JSON line must not take the client
		// down; keep it for the error surface.
		c.stderr.add("sidecar stdout: " + trimmed)
		return
	}
	// A response carries an id; a notification has a method and no id.
	if len(env.ID) > 0 && string(env.ID) != "null" {
		var id int64
		if err := json.Unmarshal(env.ID, &id); err != nil {
			var f float64
			if err2 := json.Unmarshal(env.ID, &f); err2 != nil {
				return
			}
			id = int64(f)
		}
		c.mu.Lock()
		ch := c.pending[id]
		delete(c.pending, id)
		c.mu.Unlock()
		if ch != nil {
			select {
			case ch <- env:
			default:
			}
		}
		return
	}
	if env.Method == "" {
		return
	}
	ev := Event{Type: env.Method, Data: env.Params}
	if len(env.Params) > 0 {
		var p eventParams
		if json.Unmarshal(env.Params, &p) == nil && p.Type != "" {
			ev.Type = p.Type
			ev.Data = p.Data
		}
	}
	c.dispatchEvent(ev)
}

func (c *Client) dispatchEvent(ev Event) {
	c.eventMu.RLock()
	handler := c.onEvent
	c.eventMu.RUnlock()
	if handler == nil {
		return
	}
	select {
	case c.eventCh <- ev:
	default:
		// Slow consumer: drop the oldest queued event rather than block the
		// response reader.
		select {
		case <-c.eventCh:
		default:
		}
		select {
		case c.eventCh <- ev:
		default:
		}
	}
}

// runEventLoop forwards queued notifications to the handler in order. It starts
// lazily with the first handler registration so no goroutine is created for a
// client that never receives events.
func (c *Client) startEventLoop() {
	c.stopOnce.Do(func() {
		go func() {
			for ev := range c.eventCh {
				c.eventMu.RLock()
				handler := c.onEvent
				c.eventMu.RUnlock()
				if handler != nil {
					handler(ev)
				}
			}
		}()
	})
}

func (c *Client) waitLoop(cmd *exec.Cmd, done chan struct{}, readDone chan struct{}) {
	<-readDone
	err := cmd.Wait()
	reason := "sidecar exited"
	if err != nil {
		reason = fmt.Sprintf("sidecar exited: %v", err)
	}
	c.shutdown(reason)
}

func (c *Client) drainStderr(stderr io.Reader) {
	reader := bufio.NewReaderSize(stderr, 16*1024)
	for {
		line, err := reader.ReadString('\n')
		if len(line) > 0 {
			c.stderr.add(line)
		}
		if err != nil {
			return
		}
	}
}

// Close stops the sidecar: it closes stdin so the process can exit cleanly,
// waits briefly, then kills it. Pending calls fail with ErrDisconnected.
func (c *Client) Close() {
	c.startMu.Lock()
	defer c.startMu.Unlock()
	c.stopLocked()
}

func (c *Client) stopLocked() {
	c.mu.Lock()
	if !c.running && c.cmd == nil {
		c.mu.Unlock()
		return
	}
	c.closing = true
	stdin := c.stdin
	cmd := c.cmd
	done := c.done
	c.mu.Unlock()

	if stdin != nil {
		_ = stdin.Close()
	}
	if done != nil {
		select {
		case <-done:
		case <-time.After(900 * time.Millisecond):
			if cmd != nil && cmd.Process != nil {
				_ = cmd.Process.Kill()
			}
			select {
			case <-done:
			case <-time.After(900 * time.Millisecond):
			}
		}
	}
	c.shutdown("sidecar stopped")
}

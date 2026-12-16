package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/vivaui/viva/app"
	"github.com/vivaui/viva/gfx"
	"github.com/vivaui/viva/ui"
	"github.com/vivaui/viva/window"
)

func init() {
	// AppKit requires the window loop on the main OS thread.
	runtime.LockOSThread()
}

type mediaState struct {
	Busy bool
	Path string
	Err  string
}

type appModel struct {
	client     *Client
	inv        *app.Invalidator
	pageRef    *ui.Page
	processCfg ProcessConfig

	theme        gfx.Theme
	themeChoice  string
	appliedTheme string

	started          bool
	booting          bool
	connected        bool
	statusLoaded     bool
	autoIndexStarted bool
	status           AppStatus
	keys             KeyStatus
	accounts         []Account
	settings         Settings
	sidecarErr       string
	notice           string

	tab        int
	splitChats ui.SplitterState

	// chats
	chats          []Chat
	chatFiltered   []int
	chatQuery      string
	chatList       ui.ListState
	chatLoading    bool
	chatErr        string
	chatsFetchedAt time.Time
	selectedChat   string
	chatsGen       int

	// timeline
	timelines        *TimelineStore
	timelineList     ui.ListState
	timelineChat     string
	timelineGen      int
	loadingOlder     bool
	pendingScrollEnd bool
	mediaState       map[string]*mediaState

	// search
	searchText        string
	lastSearchText    string
	searchActive      bool
	searchLoading     bool
	searchGen         int
	searchTimer       *time.Timer
	searchHits        []SearchHit
	contactHits       []Contact
	searchErr         string
	searchIndexStatus string
	searchPending     int

	// inspector / export
	exportStatus  string
	exportRunning bool

	// moments
	moments        []Moment
	momentsOffset  int
	momentsHasMore bool
	momentsLoaded  bool
	momentsLoading bool
	momentsErr     string
	momentsGen     int
	momentsList    ui.ListState

	// settings / keys
	keysModal      bool
	extracting     bool
	keyProgress    string
	keyLog         []string
	silkdecInput   string
	settingsErr    string
	settingsLoaded bool
}

func newAppModel(inv *app.Invalidator) *appModel {
	m := &appModel{
		inv:            inv,
		client:         NewClient(),
		theme:          gfx.LightTheme(),
		themeChoice:    "system",
		appliedTheme:   "system",
		booting:        true,
		splitChats:     ui.SplitterState{Pos: 280},
		timelines:      NewTimelineStore(),
		mediaState:     make(map[string]*mediaState),
		momentsHasMore: true,
		processCfg:     sidecarConfig(),
	}
	m.chatList = ui.ListState{
		NoTypeahead: true,
		Label: func(i int) string {
			if i >= 0 && i < len(m.chatFiltered) {
				return m.chats[m.chatFiltered[i]].DisplayName()
			}
			return ""
		},
	}
	m.timelineList = ui.ListState{NoTypeahead: true, Label: m.timelineLabel}
	m.momentsList = ui.ListState{
		NoTypeahead: true,
		Label: func(i int) string {
			if i >= 0 && i < len(m.moments) {
				return m.moments[i].Nickname + " " + truncate(m.moments[i].Text, 30)
			}
			return ""
		},
	}
	m.client.SetEventHandler(func(ev Event) {
		m.inv.Post(func() { m.onEvent(ev) })
	})
	return m
}

func (m *appModel) timelineLabel(i int) string {
	tl := m.timelines.Peek(m.selectedChat)
	if tl == nil || i < 0 || i >= len(tl.Rows) {
		return ""
	}
	msg := tl.Rows[i]
	return kindLabel(msg.Kind) + " " + msg.Content
}

func (m *appModel) shutdown() {
	if m.searchTimer != nil {
		m.searchTimer.Stop()
	}
	m.client.Close()
}

func main() {
	var inv app.Invalidator
	m := newAppModel(&inv)
	page := ui.NewPage(ui.PageConfig{View: m.page, Theme: &m.theme})
	m.pageRef = page
	cfg := ui.Configure(page, app.Config{
		Title:       "wechatauto — 微信只读浏览器",
		Width:       1280,
		Height:      820,
		MinWidth:    900,
		MinHeight:   600,
		Invalidator: &inv,
		OnClosed:    func() { m.shutdown() },
	})
	var canvas gfx.Canvas
	if err := app.RunCanvas(cfg, &canvas); err != nil {
		log.Fatal(err)
	}
}

// --- connection lifecycle --------------------------------------------------

func (m *appModel) boot() {
	m.connect(true)
}

func (m *appModel) connect(restart bool) {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	var err error
	if restart {
		err = m.client.Start(ctx, m.processCfg)
	} else {
		err = m.client.EnsureStarted(ctx)
	}
	cancel()
	if err != nil {
		m.inv.Post(func() {
			m.booting = false
			m.connected = false
			m.sidecarErr = err.Error()
		})
		return
	}

	ctx, cancel = context.WithTimeout(context.Background(), 20*time.Second)
	raw, perr := m.client.Call(ctx, "ping", map[string]any{})
	cancel()
	m.inv.Post(func() {
		m.booting = false
		if perr != nil {
			m.connected = false
			m.sidecarErr = perr.Error()
			return
		}
		m.connected = true
		m.sidecarErr = ""
		if obj := decodeObject(raw); obj != nil {
			if v := strField(obj, "version"); v != "" {
				m.status.Version = v
			}
		}
		m.refreshSettings()
		m.refreshStatus()
		m.refreshChats(true)
		m.loadMoments(true)
	})
}

func (m *appModel) refreshAll() {
	if !m.client.Running() {
		m.booting = true
		m.sidecarErr = ""
		m.connected = false
		go m.connect(true)
		return
	}
	m.connected = true
	m.refreshStatus()
	m.refreshChats(true)
	if m.tab == railMoments {
		m.loadMoments(true)
	}
	if m.selectedChat != "" {
		m.reloadChat()
	}
}

// callAsync runs an RPC off the window thread and hands the result to apply on
// the window thread through the Invalidator. A disconnect triggers one
// reconnect attempt before the error is surfaced.
func (m *appModel) callAsync(method string, params any, timeout time.Duration, apply func(json.RawMessage, error)) {
	go func() {
		ctx := context.Background()
		var cancel context.CancelFunc
		if timeout > 0 {
			ctx, cancel = context.WithTimeout(ctx, timeout)
		} else {
			ctx, cancel = context.WithCancel(ctx)
		}
		defer cancel()

		raw, err := m.client.Call(ctx, method, params)
		if err != nil && (errors.Is(err, ErrNotRunning) || errors.Is(err, ErrDisconnected)) {
			if rerr := m.client.EnsureStarted(ctx); rerr == nil {
				raw, err = m.client.Call(ctx, method, params)
			}
		}
		m.inv.Post(func() {
			if err != nil && (errors.Is(err, ErrNotRunning) || errors.Is(err, ErrDisconnected)) {
				m.connected = false
				m.booting = false
				m.sidecarErr = err.Error()
			}
			apply(raw, err)
		})
	}()
}

// --- settings / theme / status ---------------------------------------------

func (m *appModel) refreshSettings() {
	m.callAsync("settings.get", map[string]any{}, 10*time.Second, func(raw json.RawMessage, err error) {
		if err != nil {
			return
		}
		settings, _ := normalizeSettings(raw)
		m.settings = settings
		m.settingsLoaded = true
		if settings.Theme != "" && settings.Theme != m.appliedTheme {
			m.applyTheme(settings.Theme)
		}
		if settings.SilkdecPath != "" {
			m.silkdecInput = settings.SilkdecPath
		}
		if m.status.Account == "" && settings.LastAccount != "" {
			m.status.Account = settings.LastAccount
		}
	})
}

func (m *appModel) applyTheme(name string) {
	switch name {
	case "light", "dark", "system":
	default:
		name = "system"
	}
	m.appliedTheme = name
	m.themeChoice = name
	switch name {
	case "dark":
		m.theme = gfx.DarkTheme()
	case "light":
		m.theme = gfx.LightTheme()
	default:
		if app.SystemAppearance() == window.AppearanceDark {
			m.theme = gfx.DarkTheme()
		} else {
			m.theme = gfx.LightTheme()
		}
	}
}

func (m *appModel) saveSetting(key string, value any) {
	m.callAsync("settings.set", map[string]any{"key": key, "value": value}, 10*time.Second, func(raw json.RawMessage, err error) {
		if err != nil {
			m.settingsErr = "保存设置失败：" + err.Error()
			return
		}
		m.settingsErr = ""
		settings, _ := normalizeSettings(raw)
		if settings.Theme != "" || settings.SilkdecPath != "" || settings.LastAccount != "" {
			m.settings = settings
		}
		switch key {
		case "theme":
			if s, ok := value.(string); ok {
				m.settings.Theme = s
				m.applyTheme(s)
			}
		case "silkdec_path":
			if s, ok := value.(string); ok {
				m.settings.SilkdecPath = s
				m.silkdecInput = s
			}
		}
	})
}

func (m *appModel) refreshStatus() {
	m.callAsync("app.status", map[string]any{}, 15*time.Second, func(raw json.RawMessage, err error) {
		if err != nil {
			m.sidecarErr = err.Error()
			return
		}
		if obj := decodeObject(raw); obj != nil {
			m.connected = true
			m.statusLoaded = true
			applyAppStatus(&m.status, obj)
			if m.status.Error != "" {
				m.sidecarErr = m.status.Error
			} else if m.sidecarErr != "" && !strings.HasPrefix(m.sidecarErr, "rpc") {
				m.sidecarErr = ""
			}
			if m.status.SearchAvailable && !m.status.SearchReady &&
				!m.status.SearchBuilding && !m.autoIndexStarted {
				m.autoIndexStarted = true
				m.rebuildSearch()
			}
		}
	})
	m.callAsync("keys.status", map[string]any{}, 15*time.Second, func(raw json.RawMessage, err error) {
		if err != nil {
			return
		}
		if obj := decodeObject(raw); obj != nil {
			m.statusLoaded = true
			applyKeysStatus(&m.status, &m.keys, obj)
			if m.keys.Error != "" {
				m.status.Error = m.keys.Error
			}
			if m.status.Account == "" && m.keys.Account != "" {
				m.status.Account = m.keys.Account
			}
			if m.silkdecInput == "" && m.keys.Silkdec != "" {
				m.silkdecInput = m.keys.Silkdec
			}
		}
	})
	m.callAsync("accounts.list", map[string]any{}, 15*time.Second, func(raw json.RawMessage, err error) {
		if err != nil {
			return
		}
		obj := decodeObject(raw)
		if obj == nil {
			return
		}
		active := strField(obj, "active")
		pd := decodePage(raw, "accounts")
		m.accounts = normalizeAccounts(pd.Items, active)
		if m.status.Account == "" {
			for _, a := range m.accounts {
				if a.Active && a.Account != "" {
					m.status.Account = a.Account
					break
				}
			}
			if m.status.Account == "" && len(m.accounts) > 0 {
				m.status.Account = m.accounts[0].Account
			}
		}
	})
	m.callAsync("search.status", map[string]any{}, 15*time.Second, func(raw json.RawMessage, err error) {
		if err != nil {
			return
		}
		if obj := decodeObject(raw); obj != nil {
			applySearchStatus(&m.status, obj)
		}
	})
}

func (m *appModel) rebuildSearch() {
	if m.status.SearchBuilding {
		return
	}
	m.status.SearchBuilding = true
	m.callAsync("search.rebuild", map[string]any{}, 0, func(raw json.RawMessage, err error) {
		m.status.SearchBuilding = false
		if err != nil {
			m.settingsErr = "重建搜索索引失败：" + err.Error()
			return
		}
		m.settingsErr = ""
		obj := decodeObject(raw)
		if obj != nil {
			if ok, has := boolField(obj, "ok"); has && !ok {
				reason := strField(obj, "reason")
				if reason == "" {
					reason = "索引不可用"
				}
				m.settingsErr = "重建搜索索引失败：" + reason
			}
			if idx, ok := field(obj, "index"); ok {
				applySearchStatus(&m.status, toMap(idx))
			} else {
				applySearchStatus(&m.status, obj)
			}
		}
		m.refreshStatus()
	})
}

// --- chats -----------------------------------------------------------------

func (m *appModel) refreshChats(force bool) {
	if !force && len(m.chats) > 0 && time.Since(m.chatsFetchedAt) < 5*time.Second {
		return
	}
	if m.chatLoading {
		return
	}
	m.chatLoading = true
	m.chatErr = ""
	gen := m.chatsGen
	m.callAsync("chats.list", map[string]any{"limit": 200, "offset": 0}, 20*time.Second, func(raw json.RawMessage, err error) {
		if gen != m.chatsGen {
			return
		}
		m.chatLoading = false
		if err != nil {
			m.chatErr = err.Error()
			return
		}
		pd := decodePage(raw, "chats", "sessions")
		m.chats = normalizeChats(pd.Items)
		m.chatsFetchedAt = time.Now()
		m.rebuildChatFilter()
		if m.selectedChat == "" && len(m.chatFiltered) > 0 {
			m.openChat(m.chats[m.chatFiltered[0]].Username)
		}
	})
}

func (m *appModel) rebuildChatFilter() {
	m.chatQuery = strings.TrimSpace(m.searchText)
	m.chatFiltered = filterChats(m.chats, m.chatQuery)
	if sel := m.chatList.Selected(); sel >= len(m.chatFiltered) {
		m.chatList.Select(-1)
	}
}

// --- timeline --------------------------------------------------------------

func (m *appModel) openChat(username string) {
	if username == "" {
		return
	}
	if username == m.selectedChat {
		if tl := m.timelines.Peek(username); tl != nil && tl.Loaded {
			return
		}
	}
	m.selectedChat = username
	m.timelineChat = username
	m.timelineGen++
	m.timelineList = ui.ListState{NoTypeahead: true, Label: m.timelineLabel}
	m.mediaState = make(map[string]*mediaState)
	m.loadingOlder = false
	m.exportStatus = ""
	m.exportRunning = false

	tl := m.timelines.Get(username)
	if tl.Loaded && len(tl.Rows) > 0 {
		m.pendingScrollEnd = true
		return
	}
	m.loadFirstPage(username)
}

func (m *appModel) loadFirstPage(username string) {
	tl := m.timelines.Reset(username)
	tl.Loading = true
	gen := m.timelineGen
	m.callAsync("messages.page", map[string]any{"chat": username, "limit": defaultPageLimit, "offset": 0}, 20*time.Second, func(raw json.RawMessage, err error) {
		if gen != m.timelineGen || m.selectedChat != username {
			if stale := m.timelines.Peek(username); stale != nil {
				stale.Loading = false
			}
			return
		}
		if err != nil {
			m.timelines.SetError(username, err.Error())
			return
		}
		pd := decodePage(raw, "messages", "rows")
		msgs := normalizeMessages(pd.Items)
		if pd.Raw != nil {
			if name := strField(pd.Raw, "name"); name != "" {
				for i := range m.chats {
					if m.chats[i].Username == username && (m.chats[i].Name == "" || m.chats[i].Name == username) {
						m.chats[i].Name = name
					}
				}
			}
		}
		tl := m.timelines.ApplyPage(username, msgs, 0, defaultPageLimit, pd.HasMore)
		if len(msgs) == 0 {
			tl.HasMore = false
		}
		tl.NextCursor = pd.NextCursor
		tl.Loading = false
		m.pendingScrollEnd = true
	})
}

func (m *appModel) reloadChat() {
	chat := m.selectedChat
	if chat == "" {
		return
	}
	m.timelines.Reset(chat)
	m.timelineGen++
	m.timelineList = ui.ListState{NoTypeahead: true, Label: m.timelineLabel}
	m.mediaState = make(map[string]*mediaState)
	m.loadingOlder = false
	m.loadFirstPage(chat)
}

func (m *appModel) loadOlder() {
	chat := m.selectedChat
	if chat == "" || m.loadingOlder {
		return
	}
	tl := m.timelines.Get(chat)
	if tl.Loading || !tl.HasMore {
		return
	}
	offset := tl.NextOffset
	params := map[string]any{"chat": chat, "limit": defaultPageLimit, "offset": offset}
	if len(tl.NextCursor) == 3 {
		params["cursor"] = tl.NextCursor
	}
	tl.Loading = true
	m.loadingOlder = true
	gen := m.timelineGen
	m.callAsync("messages.page", params, 20*time.Second, func(raw json.RawMessage, err error) {
		if gen != m.timelineGen || m.selectedChat != chat {
			if stale := m.timelines.Peek(chat); stale != nil {
				stale.Loading = false
			}
			return
		}
		m.loadingOlder = false
		if err != nil {
			m.timelines.SetError(chat, err.Error())
			return
		}
		pd := decodePage(raw, "messages", "rows")
		msgs := normalizeMessages(pd.Items)
		tl := m.timelines.ApplyPage(chat, msgs, offset, defaultPageLimit, pd.HasMore)
		tl.NextCursor = pd.NextCursor
		tl.Loading = false
		if len(msgs) == 0 {
			tl.HasMore = false
		}
	})
}

func (m *appModel) mediaKey(msg Message) string {
	return m.selectedChat + "|" + msg.Key()
}

func (m *appModel) fetchMedia(msg Message) {
	chat := m.selectedChat
	if chat == "" {
		return
	}
	key := m.mediaKey(msg)
	st := &mediaState{Busy: true}
	m.mediaState[key] = st
	params := map[string]any{
		"chat":     chat,
		"local_id": msg.LocalID,
		"kind":     msg.MediaKind(),
	}
	if msg.Shard != "" {
		params["shard"] = msg.Shard
	}
	m.callAsync("media.fetch", params, 30*time.Second, func(raw json.RawMessage, err error) {
		st := m.mediaState[key]
		if st == nil {
			return
		}
		st.Busy = false
		if err != nil {
			st.Err = err.Error()
			return
		}
		obj := decodeObject(raw)
		if obj == nil {
			st.Err = "无效的响应"
			return
		}
		found, hasFound := boolField(obj, "found")
		path := strField(obj, "path", "saved_path")
		reason := strField(obj, "reason")
		if hasFound && !found {
			st.Err = fallback(reason, "未找到本地媒体")
			return
		}
		if path == "" {
			// Forwarded-chat exports return a manifest instead of one path.
			if manifest, ok := field(obj, "manifest"); ok {
				if mm := toMap(manifest); mm != nil {
					files := toMapSlice(mm["files"])
					if len(files) > 0 {
						st.Path = strField(files[0], "path")
					}
					if missing := toMapSlice(mm["missing"]); st.Path == "" && len(missing) > 0 {
						st.Err = "转发内文件未落盘：" + fallback(strField(missing[0], "title"), "未知文件")
					}
				}
			}
			if st.Path == "" && st.Err == "" {
				st.Err = fallback(reason, "未找到本地媒体")
			}
			return
		}
		st.Path = path
	})
}

func (m *appModel) openPath(path string) {
	if path == "" {
		return
	}
	if err := exec.Command("open", path).Start(); err != nil {
		m.notice = "无法打开文件：" + err.Error()
	}
}

func (m *appModel) startExport() {
	chat := m.selectedChat
	if chat == "" || m.exportRunning {
		return
	}
	name := chat
	for _, c := range m.chats {
		if c.Username == chat {
			name = c.DisplayName()
			break
		}
	}
	out := filepath.Join(defaultExportRoot(), sanitizeName(name+"_"+chat)+".txt")
	m.exportRunning = true
	m.exportStatus = "正在导出到 " + out + " …"
	m.callAsync("export.run", map[string]any{"chat": chat, "out": out, "format": "text"}, 0, func(raw json.RawMessage, err error) {
		m.exportRunning = false
		if err != nil {
			m.exportStatus = "导出失败：" + err.Error()
			return
		}
		obj := decodeObject(raw)
		if obj == nil {
			m.exportStatus = "导出完成（无响应详情）"
			return
		}
		path := fallback(strField(obj, "path"), out)
		count := intField(obj, "count")
		m.exportStatus = fmt.Sprintf("已导出 %d 条消息到 %s", count, path)
	})
}

func defaultExportRoot() string {
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return filepath.Join(os.TempDir(), "wechatauto-export")
	}
	return filepath.Join(home, "Downloads", "wechatauto-export")
}

func sanitizeName(s string) string {
	var b strings.Builder
	for _, r := range s {
		switch r {
		case '/', '\\', ':', '*', '?', '"', '<', '>', '|', 0:
			b.WriteRune('_')
		default:
			if r < 0x20 {
				b.WriteRune('_')
			} else {
				b.WriteRune(r)
			}
		}
	}
	out := strings.TrimSpace(b.String())
	if out == "" {
		return "chat"
	}
	if len([]rune(out)) > 80 {
		out = string([]rune(out)[:80])
	}
	return out
}

// --- search ----------------------------------------------------------------

func (m *appModel) syncSearchInput() {
	if m.searchText == m.lastSearchText {
		return
	}
	m.lastSearchText = m.searchText
	m.searchGen++
	gen := m.searchGen
	if m.searchTimer != nil {
		m.searchTimer.Stop()
		m.searchTimer = nil
	}
	m.rebuildChatFilter()
	q := strings.TrimSpace(m.searchText)
	if q == "" {
		m.searchActive = false
		m.searchLoading = false
		m.searchPending = 0
		m.searchHits = nil
		m.contactHits = nil
		m.searchErr = ""
		m.searchIndexStatus = ""
		return
	}
	m.searchTimer = time.AfterFunc(250*time.Millisecond, func() {
		m.inv.Post(func() {
			if m.searchGen == gen {
				m.runSearch()
			}
		})
	})
}

func (m *appModel) clearSearch() {
	m.searchGen++
	if m.searchTimer != nil {
		m.searchTimer.Stop()
		m.searchTimer = nil
	}
	m.searchText = ""
	m.lastSearchText = ""
	m.searchActive = false
	m.searchLoading = false
	m.searchPending = 0
	m.searchHits = nil
	m.contactHits = nil
	m.searchErr = ""
	m.searchIndexStatus = ""
	m.rebuildChatFilter()
}

func (m *appModel) runSearch() {
	q := strings.TrimSpace(m.searchText)
	if q == "" {
		m.clearSearch()
		return
	}
	gen := m.searchGen
	m.searchActive = true
	m.searchLoading = true
	m.searchPending = 2
	m.searchErr = ""
	m.searchIndexStatus = ""
	m.searchHits = nil
	m.contactHits = nil

	m.callAsync("search.query", map[string]any{"query": q, "limit": 50, "kind": "messages"}, 20*time.Second, func(raw json.RawMessage, err error) {
		if gen != m.searchGen {
			return
		}
		m.searchPending--
		if m.searchPending <= 0 {
			m.searchLoading = false
		}
		if err != nil {
			m.searchErr = err.Error()
			return
		}
		obj := decodeObject(raw)
		pd := decodePage(raw, "messages", "results")
		m.searchHits = normalizeSearchHits(pd.Items)
		sortSearchHits(m.searchHits)
		if obj != nil {
			if avail, ok := boolField(obj, "available"); ok && !avail {
				reason := strField(obj, "reason")
				if idx, ok := field(obj, "index"); ok {
					if im := toMap(idx); im != nil {
						applySearchStatus(&m.status, im)
						if reason == "" {
							reason = strField(im, "reason")
						}
					}
				}
				m.searchIndexStatus = fallback(reason, "搜索索引不可用，可在“设置”中重建索引。")
			} else if idx, ok := field(obj, "index"); ok {
				if im := toMap(idx); im != nil {
					applySearchStatus(&m.status, im)
				}
			}
		}
	})
	m.callAsync("contacts.search", map[string]any{"query": q, "limit": 20}, 20*time.Second, func(raw json.RawMessage, err error) {
		if gen != m.searchGen {
			return
		}
		m.searchPending--
		if m.searchPending <= 0 {
			m.searchLoading = false
		}
		if err != nil {
			if m.searchErr == "" {
				m.searchErr = err.Error()
			}
			return
		}
		pd := decodePage(raw, "contacts", "results")
		m.contactHits = normalizeContacts(pd.Items)
	})
}

func (m *appModel) openChatFromSearch(username string) {
	m.clearSearch()
	m.openChat(username)
}

// --- moments ---------------------------------------------------------------

func (m *appModel) loadMoments(reset bool) {
	if m.momentsLoading {
		return
	}
	if !reset && (m.momentsLoaded && !m.momentsHasMore) {
		return
	}
	if reset {
		m.momentsGen++
		m.moments = nil
		m.momentsOffset = 0
		m.momentsHasMore = true
		m.momentsLoaded = false
		m.momentsErr = ""
		m.momentsList = ui.ListState{
			NoTypeahead: true,
			Label: func(i int) string {
				if i >= 0 && i < len(m.moments) {
					return m.moments[i].Nickname + " " + truncate(m.moments[i].Text, 30)
				}
				return ""
			},
		}
	}
	gen := m.momentsGen
	offset := m.momentsOffset
	m.momentsLoading = true
	m.callAsync("moments.page", map[string]any{"limit": 20, "offset": offset}, 20*time.Second, func(raw json.RawMessage, err error) {
		if gen != m.momentsGen {
			return
		}
		m.momentsLoading = false
		if err != nil {
			m.momentsErr = err.Error()
			return
		}
		m.momentsErr = ""
		pd := decodePage(raw, "moments", "feeds")
		items := normalizeMoments(pd.Items)
		if reset {
			m.moments = items
		} else {
			seen := make(map[string]struct{}, len(m.moments))
			for _, mm := range m.moments {
				seen[mm.ID] = struct{}{}
			}
			for _, mm := range items {
				if _, dup := seen[mm.ID]; dup {
					continue
				}
				seen[mm.ID] = struct{}{}
				m.moments = append(m.moments, mm)
			}
		}
		m.momentsLoaded = true
		m.momentsOffset = offset + len(items)
		if pd.NextOff != nil {
			m.momentsOffset = *pd.NextOff
		}
		hasMore := len(items) >= 20
		if pd.HasMore != nil {
			hasMore = *pd.HasMore
		}
		if len(items) == 0 {
			hasMore = false
		}
		m.momentsHasMore = hasMore
	})
}

func (m *appModel) loadMoreMoments() {
	if m.momentsLoading || !m.momentsHasMore {
		return
	}
	m.loadMoments(false)
}

// --- keys extraction -------------------------------------------------------

func (m *appModel) confirmExtract() {
	if m.extracting {
		return
	}
	m.extracting = true
	m.keyProgress = "正在启动密钥提取…"
	m.keyLog = nil
	m.callAsync("keys.extract", map[string]any{"confirm": true}, 0, func(raw json.RawMessage, err error) {
		m.extracting = false
		if err != nil {
			m.keyProgress = "提取失败：" + err.Error()
			return
		}
		obj := decodeObject(raw)
		ok := false
		if obj != nil {
			ok, _ = boolField(obj, "ok")
			if rc := intField(obj, "returncode"); rc != 0 && !ok {
				m.keyProgress = fmt.Sprintf("提取失败（返回码 %d）", rc)
			}
		}
		if ok {
			m.keyProgress = "密钥提取完成"
		} else if m.keyProgress == "" || strings.HasPrefix(m.keyProgress, "正在") {
			m.keyProgress = "密钥提取未成功，请查看日志"
		}
		m.refreshStatus()
		m.refreshChats(true)
		if m.selectedChat != "" {
			m.reloadChat()
		}
	})
}

// --- events ----------------------------------------------------------------

func (m *appModel) onEvent(ev Event) {
	switch ev.Type {
	case "keys.progress":
		obj := decodeObject(ev.Data)
		if obj == nil {
			return
		}
		line := strField(obj, "line")
		if line == "" {
			if inner, ok := field(obj, "event"); ok {
				if im := toMap(inner); im != nil {
					line = strField(im, "step", "status", "message")
				}
			}
		}
		if line == "" {
			return
		}
		m.keyProgress = line
		m.keyLog = append(m.keyLog, line)
		if len(m.keyLog) > 8 {
			m.keyLog = m.keyLog[len(m.keyLog)-8:]
		}
	case "export.progress":
		obj := decodeObject(ev.Data)
		if obj == nil {
			return
		}
		done := intField(obj, "done")
		total := intField(obj, "total")
		if total > 0 {
			m.exportStatus = fmt.Sprintf("导出进度 %d/%d", done, total)
		} else if done > 0 {
			m.exportStatus = fmt.Sprintf("已导出 %d 条…", done)
		}
	case "listener.status":
		if obj := decodeObject(ev.Data); obj != nil {
			applyListenerStatus(&m.status, obj)
		}
	case "message.new":
		obj := decodeObject(ev.Data)
		if obj == nil {
			return
		}
		msgs := normalizeMessages([]map[string]any{obj})
		if len(msgs) == 0 {
			return
		}
		msg := msgs[0]
		chat := msg.Chat
		if chat == "" {
			chat = strField(obj, "username", "talker")
		}
		if chat == "" {
			return
		}
		updated := false
		for i := range m.chats {
			if m.chats[i].Username == chat {
				m.chats[i].Summary = msg.Content
				m.chats[i].LastTime = msg.Time
				m.chats[i].LastSender = msg.SenderName
				if chat != m.selectedChat {
					m.chats[i].Unread++
				}
				updated = true
				break
			}
		}
		m.notice = "新消息：" + fallback(chat, "会话")
		if !updated {
			// Unknown chat: refresh the list on the short TTL instead of
			// hammering the DB for every event.
			m.refreshChats(false)
		}
		// If this chat is open and the user is near the newest end, append the
		// message to the bounded timeline so it shows without a full reload.
		if chat == m.selectedChat {
			tl := m.timelines.Peek(chat)
			if tl != nil && tl.Loaded && tl.NextOffset <= maxTimelineRows {
				// Messages arrive newest-first from the server; append if new.
				dup := false
				for _, existing := range tl.Rows {
					if existing.Key() == msg.Key() {
						dup = true
						break
					}
				}
				if !dup {
					tl.Rows = append(tl.Rows, msg)
					if len(tl.Rows) > maxTimelineRows {
						tl.Rows = tl.Rows[len(tl.Rows)-maxTimelineRows:]
					}
				}
			}
		}
	}
}

// --- sidecar process resolution --------------------------------------------

func sidecarConfig() ProcessConfig {
	cwd, _ := os.Getwd()
	root := findRepoRoot(cwd)
	py := strings.TrimSpace(os.Getenv("WECHATAUTO_PYTHON"))
	if py == "" {
		candidate := filepath.Join(root, ".venv", "bin", "python")
		if st, err := os.Stat(candidate); err == nil && !st.IsDir() {
			py = candidate
		} else {
			py = "python3"
		}
	}
	args := []string{"-m", "wechatauto", "serve"}
	if extra := strings.Fields(os.Getenv("WECHATAUTO_SERVE_ARGS")); len(extra) > 0 {
		args = append(args, extra...)
	}
	env := append(os.Environ(), "PYTHONUNBUFFERED=1", "PYTHONIOENCODING=utf-8")
	return ProcessConfig{
		Command: append([]string{py}, args...),
		Dir:     root,
		Env:     env,
	}
}

func findRepoRoot(cwd string) string {
	if fileExists(filepath.Join(cwd, "wechatauto", "__main__.py")) {
		return cwd
	}
	parent := filepath.Dir(cwd)
	if fileExists(filepath.Join(parent, "wechatauto", "__main__.py")) {
		return parent
	}
	if exe, err := os.Executable(); err == nil {
		dir := filepath.Dir(exe)
		for range 5 {
			if fileExists(filepath.Join(dir, "wechatauto", "__main__.py")) {
				return dir
			}
			next := filepath.Dir(dir)
			if next == dir {
				break
			}
			dir = next
		}
	}
	if filepath.Base(cwd) == "ui" {
		return parent
	}
	return cwd
}

func fileExists(path string) bool {
	st, err := os.Stat(path)
	return err == nil && !st.IsDir()
}

package main

import (
	"strings"
	"testing"

	"github.com/vivaui/viva/app"
	"github.com/vivaui/viva/gfx"
	"github.com/vivaui/viva/ui"
)

func openHeadless(t *testing.T, m *appModel) *app.Driver {
	t.Helper()
	inv := new(app.Invalidator)
	m.inv = inv
	page := ui.NewPage(ui.PageConfig{View: m.page, Theme: &m.theme})
	m.pageRef = page
	driver, err := app.NewDriver(ui.Configure(page, app.Config{
		Width: 1280, Height: 820, Invalidator: inv,
		OnClosed: func() { m.shutdown() },
	}), nil)
	if err != nil {
		t.Fatalf("new driver: %v", err)
	}
	t.Cleanup(driver.Close)
	return driver
}

func hasSnapshotText(driver *app.Driver, want string) bool {
	for _, label := range driver.Snapshot().Labels {
		if strings.Contains(label.Value, want) {
			return true
		}
	}
	return false
}

func clickControl(t *testing.T, driver *app.Driver, name string) {
	t.Helper()
	hits := driver.Snapshot().Hits
	for i := len(hits) - 1; i >= 0; i-- {
		hit := hits[i]
		if hit.Label == name && !hit.IsLabel && !hit.Backdrop && !hit.ID.IsZero() {
			b := hit.Bounds
			if err := driver.Click(b.X+b.Width/2, b.Y+b.Height/2); err != nil {
				t.Fatalf("click %q: %v", name, err)
			}
			return
		}
	}
	t.Fatalf("no control named %q on screen", name)
}

func populatedModel() *appModel {
	m := newAppModel(new(app.Invalidator))
	m.started = true
	m.booting = false
	m.connected = true
	m.status = AppStatus{
		Version: "1.3.0", Account: "wxid_test", NickName: "Tester", DBDir: "/tmp/db",
		KeysReady: true, KeysTotal: 3, KeysValid: 3, ImageKey: true,
		SearchAvailable: true, SearchReady: true, SearchIndexed: 12,
	}
	m.chats = normalizeChats([]map[string]any{
		{"username": "alice", "name": "Alice", "unread": 2, "summary": "hello there", "last_time": 1700000000},
		{"username": "team@chatroom", "name": "Team", "summary": "meeting", "last_time": 1700000100},
	})
	m.rebuildChatFilter()
	m.selectedChat = "alice"
	tl := m.timelines.Get("alice")
	tl.Rows = []Message{
		{LocalID: 1, Seq: 1, Shard: "m0", Chat: "alice", SenderName: "Alice", Time: 1700000000, Kind: "text", Type: "文本", Content: "hello there"},
		{LocalID: 2, Seq: 2, Shard: "m0", Chat: "alice", SenderName: "Alice", Time: 1700000010, Kind: "image", Type: "图片", Content: "[图片]"},
	}
	tl.Loaded = true
	tl.HasMore = true
	tl.NextOffset = 2
	m.moments = normalizeMoments([]map[string]any{
		{"id": "f1", "username": "alice", "nickname": "Alice", "text": "a moment", "create_time": 1700000000, "likes": []any{"Bob"}, "comments": []any{map[string]any{"nickname": "Bob", "content": "nice"}}},
	})
	m.momentsLoaded = true
	m.momentsHasMore = false
	return m
}

func TestViewsPaintAndNavigate(t *testing.T) {
	m := populatedModel()
	driver := openHeadless(t, m)

	// Chats pane, timeline and inspector all paint.
	for _, want := range []string{"Alice", "hello there", "会话详情", "只读模式", "Team"} {
		if !hasSnapshotText(driver, want) {
			t.Errorf("initial paint missing %q", want)
		}
	}

	// Switch to Moments; rows render.
	clickControl(t, driver, "朋友圈")
	if m.tab != railMoments {
		t.Fatalf("tab = %d, want moments", m.tab)
	}
	if !hasSnapshotText(driver, "a moment") {
		t.Error("moments paint missing row text")
	}

	// Switch to Settings; status and key extraction modal open.
	clickControl(t, driver, "设置")
	if m.tab != railSettings {
		t.Fatalf("tab = %d, want settings", m.tab)
	}
	if !hasSnapshotText(driver, "运行状态") {
		t.Error("settings paint missing status section")
	}
	clickControl(t, driver, "提取密钥…")
	if !m.keysModal {
		t.Fatal("keys modal did not open")
	}
	if !hasSnapshotText(driver, "退出并重新打开微信") {
		t.Error("keys modal warning missing")
	}
	clickControl(t, driver, "取消")
	if m.keysModal {
		t.Fatal("keys modal did not close on cancel")
	}
}

func TestViewsOnboardingWhenDisconnected(t *testing.T) {
	m := newAppModel(new(app.Invalidator))
	m.started = true
	m.booting = false
	m.connected = false
	m.sidecarErr = "sidecar exited: exit status 1"
	driver := openHeadless(t, m)
	for _, want := range []string{"无法连接微信数据服务", "重试连接", "sidecar exited"} {
		if !hasSnapshotText(driver, want) {
			t.Errorf("onboarding missing %q", want)
		}
	}
}

func TestViewsKeysMissingHelp(t *testing.T) {
	m := populatedModel()
	m.status.KeysReady = false
	m.status.KeysValid = 0
	m.status.KeysTotal = 3
	m.chats = nil
	m.chatFiltered = nil
	m.selectedChat = ""
	driver := openHeadless(t, m)
	for _, want := range []string{"数据库密钥未就绪", "有效密钥 0 / 3", "提取密钥…"} {
		if !hasSnapshotText(driver, want) {
			t.Errorf("keys help missing %q", want)
		}
	}
}

func TestViewsSearchResultsPaint(t *testing.T) {
	m := populatedModel()
	m.searchText = "hello"
	m.lastSearchText = "hello"
	m.searchGen++
	m.searchActive = true
	m.searchHits = []SearchHit{{Chat: "alice", ChatName: "Alice", Snippet: "hello there", CreateTime: 1700000000, Type: "文本"}}
	m.contactHits = []Contact{{Username: "bob", NickName: "Bob"}}
	driver := openHeadless(t, m)
	for _, want := range []string{"搜索结果", "Bob", "hello there"} {
		if !hasSnapshotText(driver, want) {
			t.Errorf("search paint missing %q", want)
		}
	}
}

// Keep gfx imported for the driver's Hit bounds in clickControl.
var _ gfx.Hit

package main

import (
	"encoding/json"
	"strings"
	"testing"
)

func msg(localID, seq, ts int64, content string) Message {
	return Message{LocalID: localID, Seq: seq, Time: ts, Content: content, Shard: "m0", Kind: "text"}
}

func TestDecodePageShapes(t *testing.T) {
	pd := decodePage(json.RawMessage(`{"items":[{"a":1},{"a":2}],"has_more":true,"next_offset":50}`), "chats")
	if len(pd.Items) != 2 {
		t.Fatalf("items = %d, want 2", len(pd.Items))
	}
	if pd.HasMore == nil || !*pd.HasMore {
		t.Fatal("has_more not parsed")
	}
	if pd.NextOff == nil || *pd.NextOff != 50 {
		t.Fatalf("next_offset = %v", pd.NextOff)
	}

	// Bare arrays are accepted for endpoints that return a list directly.
	pd = decodePage(json.RawMessage(`[{"a":1}]`))
	if len(pd.Items) != 1 || pd.HasMore != nil {
		t.Fatalf("bare array decode = %+v", pd)
	}

	// A named list key works as a fallback.
	pd = decodePage(json.RawMessage(`{"chats":[{"username":"u"}],"has_more":false}`), "chats")
	if len(pd.Items) != 1 || pd.HasMore == nil || *pd.HasMore {
		t.Fatalf("named list decode = %+v", pd)
	}

	// Null/empty never panics.
	if pd := decodePage(json.RawMessage(`null`)); len(pd.Items) != 0 {
		t.Fatalf("null decode = %+v", pd)
	}
}

func TestNormalizeChatsAndFilter(t *testing.T) {
	items := []map[string]any{
		{"username": "alice", "name": "Alice", "unread": json.Number("3"), "summary": "hi", "last_time": json.Number("1700000000000")},
		{"username": "team@chatroom", "nick_name": "Team", "summary": "meeting"},
		{"username": "alice", "name": "duplicate"},
		{"username": "", "name": "skip"},
	}
	chats := normalizeChats(items)
	if len(chats) != 2 {
		t.Fatalf("chats = %d, want 2", len(chats))
	}
	if chats[0].Name != "Alice" || chats[0].Unread != 3 || chats[0].LastTime != 1700000000 {
		t.Fatalf("chat[0] = %+v", chats[0])
	}
	if chats[1].DisplayName() != "Team" || !chats[1].IsGroup() {
		t.Fatalf("chat[1] = %+v", chats[1])
	}
	if chats[0].IsGroup() {
		t.Fatal("alice marked as group")
	}

	idx := filterChats(chats, "team")
	if len(idx) != 1 || idx[0] != 1 {
		t.Fatalf("filter team = %v", idx)
	}
	if idx := filterChats(chats, "hi"); len(idx) != 1 || idx[0] != 0 {
		t.Fatalf("filter summary = %v", idx)
	}
	if idx := filterChats(chats, "zzz"); len(idx) != 0 {
		t.Fatalf("filter miss = %v", idx)
	}
	if idx := filterChats(chats, "  "); len(idx) != 2 {
		t.Fatalf("filter blank = %v", idx)
	}
}

func TestNormalizeMessagesAndKinds(t *testing.T) {
	items := []map[string]any{
		{"local_id": json.Number("10"), "type": "文本", "sender_username": "u1", "create_time": json.Number("1700000000000"), "content": "hello", "sort_seq": json.Number("5"), "shard": "m0"},
		{"local_id": json.Number("11"), "type": "图片", "sender_username": "u2", "content": "[图片]", "sort_seq": json.Number("6")},
		{"local_id": json.Number("12"), "type": "语音", "content": "[语音]", "sort_seq": json.Number("7")},
		{"local_id": json.Number("13"), "type": "视频", "content": "[视频]", "sort_seq": json.Number("8")},
		{"local_id": json.Number("14"), "type": "文件", "content": "a.pdf", "sort_seq": json.Number("9")},
		{"local_id": json.Number("15"), "type": "合并转发", "content": "chat history", "sort_seq": json.Number("10")},
		{"local_id": json.Number("16"), "type": "", "content": "[图片 md5=abc]", "sort_seq": json.Number("11")},
	}
	msgs := normalizeMessages(items)
	if len(msgs) != len(items) {
		t.Fatalf("msgs = %d", len(msgs))
	}
	if msgs[0].Time != 1700000000 {
		t.Fatalf("ms timestamp not normalised: %d", msgs[0].Time)
	}
	if msgs[0].Kind != "text" || msgs[0].SenderName != "u1" || msgs[0].Content != "hello" {
		t.Fatalf("msg[0] = %+v", msgs[0])
	}
	wantKinds := []string{"text", "image", "voice", "video", "file", "forward", "image"}
	for i, want := range wantKinds {
		if msgs[i].Kind != want {
			t.Errorf("msg[%d].Kind = %q, want %q", i, msgs[i].Kind, want)
		}
	}
	for i, want := range []string{"", "image", "voice", "video", "file", "forward", "image"} {
		if got := msgs[i].MediaKind(); got != want {
			t.Errorf("msg[%d].MediaKind() = %q, want %q", i, got, want)
		}
	}
	if msgs[1].Type != "图片" {
		t.Errorf("msg[1].Type = %q", msgs[1].Type)
	}
}

func TestNormalizeMomentsAndInteractions(t *testing.T) {
	items := []map[string]any{
		{
			"id": "feed1", "username": "u1", "nickname": "Alice", "text": "hello",
			"create_time": json.Number("1700000000"),
			"images":      []any{map[string]any{"md5": "a"}, map[string]any{"md5": "b"}},
			"videos":      []any{map[string]any{"md5": "v"}},
			"likes":       []any{map[string]any{"nickname": "Bob"}},
			"comments":    []any{map[string]any{"nickname": "Bob", "content": "nice"}},
		},
	}
	moments := normalizeMoments(items)
	if len(moments) != 1 {
		t.Fatalf("moments = %d", len(moments))
	}
	m := moments[0]
	if m.ImageCount != 2 || m.VideoCount != 1 || m.LikeCount != 1 || m.CommentCount != 1 {
		t.Fatalf("moment counts = %+v", m)
	}
	if len(m.Likes) != 1 || m.Likes[0] != "Bob" {
		t.Fatalf("likes = %v", m.Likes)
	}
	if len(m.Comments) != 1 || m.Comments[0] != "Bob：nice" {
		t.Fatalf("comments = %v", m.Comments)
	}

	ins := normalizeInteractions([]map[string]any{
		{"local_id": json.Number("1"), "type": json.Number("1"), "from_nickname": "Bob", "create_time": json.Number("1700000000")},
		{"local_id": json.Number("2"), "type": json.Number("2"), "from_nickname": "Bob", "content": "hi", "unread": true},
	})
	if len(ins) != 2 || ins[0].Content != "赞" || !ins[1].Unread {
		t.Fatalf("interactions = %+v", ins)
	}
}

func TestTimelineApplyPagePrependDedupeAndOrder(t *testing.T) {
	s := NewTimelineStore()

	// Server page is newest-first; rows must become oldest-first.
	page0 := []Message{msg(4, 4, 400, "d"), msg(3, 3, 300, "c"), msg(2, 2, 200, "b")}
	tl := s.ApplyPage("chat", page0, 0, 3, nil)
	if got := rowsContent(tl.Rows); got != "b,c,d" {
		t.Fatalf("rows after page0 = %s", got)
	}
	if tl.NextOffset != 3 {
		t.Fatalf("next offset = %d, want 3", tl.NextOffset)
	}
	if !tl.HasMore {
		t.Fatal("hasMore should default to len(page) >= limit")
	}

	// Older page prepends; a duplicate (b) is skipped.
	page1 := []Message{msg(2, 2, 200, "b"), msg(1, 1, 100, "a")}
	tl = s.ApplyPage("chat", page1, 3, 3, new(true))
	if got := rowsContent(tl.Rows); got != "a,b,c,d" {
		t.Fatalf("rows after page1 = %s", got)
	}
	if tl.NextOffset != 5 {
		t.Fatalf("next offset = %d, want 5", tl.NextOffset)
	}

	// Explicit has_more=false wins.
	page2 := []Message{msg(0, 0, 50, "z")}
	tl = s.ApplyPage("chat", page2, 5, 3, new(false))
	if got := rowsContent(tl.Rows); got != "z,a,b,c,d" {
		t.Fatalf("rows after page2 = %s", got)
	}
	if tl.HasMore {
		t.Fatal("hasMore should follow explicit false")
	}

	// An ascending page is not reversed.
	asc := []Message{msg(6, 6, 600, "e"), msg(7, 7, 700, "f")}
	tl = s.ApplyPage("chat", asc, 0, 2, nil)
	if got := rowsContent(tl.Rows); got != "e,f" {
		t.Fatalf("ascending page rows = %s", got)
	}
}

func TestTimelineTrimAndCacheEviction(t *testing.T) {
	s := NewTimelineStore()
	s.maxRows = 4
	s.maxChats = 2

	// 3 + 3 rows -> trimmed to the newest 4 (oldest dropped).
	s.ApplyPage("a", []Message{msg(3, 3, 300, "c"), msg(2, 2, 200, "b"), msg(1, 1, 100, "a")}, 0, 3, new(true))
	tl := s.ApplyPage("a", []Message{msg(0, 0, 50, "z"), msg(-1, -1, 40, "y"), msg(-2, -2, 30, "x")}, 3, 3, new(true))
	if got := rowsContent(tl.Rows); got != "z,a,b,c" {
		t.Fatalf("trimmed rows = %s", got)
	}
	if len(tl.Rows) > s.maxRows {
		t.Fatalf("rows = %d > max %d", len(tl.Rows), s.maxRows)
	}
	// NextOffset still tracks server position, not trimmed length.
	if tl.NextOffset != 6 {
		t.Fatalf("next offset after trim = %d, want 6", tl.NextOffset)
	}

	s.Get("b")
	s.Get("c")
	if s.Peek("a") != nil {
		t.Fatal("oldest chat was not evicted")
	}
	if s.Peek("b") == nil || s.Peek("c") == nil {
		t.Fatal("recent chats missing after eviction")
	}
	// Touching b makes it most recent so c is evicted next.
	s.Get("b")
	s.Get("d")
	if s.Peek("c") != nil || s.Peek("b") == nil {
		t.Fatal("LRU order not respected")
	}
}

func TestTimelineResetAndErrors(t *testing.T) {
	s := NewTimelineStore()
	s.ApplyPage("chat", []Message{msg(1, 1, 100, "a")}, 0, 1, new(false))
	s.SetError("chat", "boom")
	tl := s.Peek("chat")
	if tl.Err != "boom" || len(tl.Rows) != 1 || tl.Loading {
		t.Fatalf("after error = %+v", tl)
	}
	tl = s.Reset("chat")
	if len(tl.Rows) != 0 || tl.NextOffset != 0 || tl.Loaded || !tl.HasMore || tl.Err != "" {
		t.Fatalf("after reset = %+v", tl)
	}
}

func TestSettingsAndStatusParsing(t *testing.T) {
	settings, path := normalizeSettings(json.RawMessage(`{"settings":{"silkdec_path":"/bin/silk","theme":"dark","last_account":"wxid_x"},"path":"/tmp/settings.json"}`))
	if settings.SilkdecPath != "/bin/silk" || settings.Theme != "dark" || settings.LastAccount != "wxid_x" {
		t.Fatalf("settings = %+v", settings)
	}
	if path != "/tmp/settings.json" {
		t.Fatalf("settings path = %q", path)
	}
	// Flat shape is tolerated too.
	flat, _ := normalizeSettings(json.RawMessage(`{"theme":"light"}`))
	if flat.Theme != "light" {
		t.Fatalf("flat settings = %+v", flat)
	}

	var st AppStatus
	applyAppStatus(&st, decodeObject(json.RawMessage(`{
		"version":"1.2.3","account":"wxid_a","nick_name":"Alice","db_dir":"/data",
		"ready":true,"keys":{"total":4,"valid":4,"ready":true},"image_key":true,
		"search":{"available":true,"ready":true,"indexed":42},
		"listener":{"running":false,"chats":["a"],"all":false,"interval":2}
	}`)))
	if st.Version != "1.2.3" || st.Account != "wxid_a" || !st.Ready || !st.KeysReady || !st.ImageKey {
		t.Fatalf("status = %+v", st)
	}
	if st.KeysTotal != 4 || st.KeysValid != 4 || st.SearchIndexed != 42 || !st.SearchReady {
		t.Fatalf("status details = %+v", st)
	}

	var ks KeyStatus
	applyKeysStatus(&st, &ks, decodeObject(json.RawMessage(`{"account":"wxid_a","total":3,"valid":2,"ready":false,"image_key":false,"missing":["a.key","b.key"],"error":"missing keys"}`)))
	if ks.Ready || st.KeysReady || st.KeysValid != 2 || len(st.KeysMissing) != 2 || st.Error != "" {
		t.Fatalf("keys status = %+v / app status = %+v", ks, st)
	}
}

func TestSanitizeNameAndTruncate(t *testing.T) {
	if got := sanitizeName("a/b:c*d"); got != "a_b_c_d" {
		t.Fatalf("sanitizeName = %q", got)
	}
	if got := sanitizeName("   "); got != "chat" {
		t.Fatalf("sanitizeName blank = %q", got)
	}
	if got := truncate("你好世界", 3); got != "你好…" {
		t.Fatalf("truncate = %q", got)
	}
	if got := truncate("abc", 5); got != "abc" {
		t.Fatalf("truncate short = %q", got)
	}
	if got := sortSearchHitsOrder(); got != "new,old" {
		t.Fatalf("sortSearchHits = %s", got)
	}
	if got := formatTimestamp(0); got != "" {
		t.Fatalf("formatTimestamp(0) = %q", got)
	}
}

func sortSearchHitsOrder() string {
	hits := []SearchHit{{Chat: "old", CreateTime: 100}, {Chat: "new", CreateTime: 200}}
	sortSearchHits(hits)
	parts := make([]string, len(hits))
	for i, h := range hits {
		parts[i] = h.Chat
	}
	return strings.Join(parts, ",")
}

func rowsContent(rows []Message) string {
	parts := make([]string, len(rows))
	for i, m := range rows {
		parts[i] = m.Content
	}
	return strings.Join(parts, ",")
}

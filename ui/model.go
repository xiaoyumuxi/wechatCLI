package main

import (
	"encoding/json"
	"html"
	"regexp"
	"sort"
	"strings"
	"time"
	"unicode/utf8"
)

// Chat is one row of chats.list.
type Chat struct {
	Username   string
	Name       string
	Unread     int
	Summary    string
	LastTime   int64
	LastSender string
}

func (c Chat) DisplayName() string {
	if c.Name != "" {
		return c.Name
	}
	if c.Username != "" {
		return c.Username
	}
	return "(未知会话)"
}

// IsGroup reports whether the chat username is a WeChat group id.
func (c Chat) IsGroup() bool { return strings.HasSuffix(c.Username, "@chatroom") }

// Message is one row of messages.page, normalised for display.
type Message struct {
	LocalID      int64
	ServerID     int64
	Seq          int64
	Shard        string
	Chat         string
	Sender       string
	SenderName   string
	SenderID     int64
	Time         int64
	Type         string
	Kind         string
	Content      string
	Display      string
	IsSelf       bool
	HasMediaKind bool
}

// MediaKind returns the media.fetch kind for messages that carry media, or "".
func (m Message) MediaKind() string {
	switch m.Kind {
	case "image", "voice", "video", "file", "forward":
		return m.Kind
	}
	return ""
}

// Key identifies a message within a chat, tolerant of missing local ids.
func (m Message) Key() string {
	if m.LocalID != 0 {
		return m.Shard + ":" + itoa(m.LocalID)
	}
	return m.Shard + ":" + itoa(m.Seq) + ":" + itoa(m.Time) + ":" + m.Content
}

// Moment is one row of moments.page.
type Moment struct {
	ID           string
	Username     string
	Nickname     string
	Text         string
	Location     string
	CreateTime   int64
	Images       []string
	Videos       []string
	Likes        []string
	Comments     []string
	ImageCount   int
	VideoCount   int
	LikeCount    int
	CommentCount int
}

// Interaction is one row of moments.interactions.
type Interaction struct {
	LocalID    int64
	CreateTime int64
	Type       int
	FeedID     string
	FromName   string
	ToName     string
	Content    string
	Unread     bool
}

// SearchHit is one row of search.query.
type SearchHit struct {
	Chat       string
	ChatName   string
	LocalID    int64
	Shard      string
	Type       string
	Sender     string
	CreateTime int64
	Snippet    string
}

// Contact is one row of contacts.search.
type Contact struct {
	Username string
	NickName string
	Remark   string
	Name     string
}

func (c Contact) DisplayName() string {
	if c.Remark != "" {
		return c.Remark
	}
	if c.Name != "" {
		return c.Name
	}
	if c.NickName != "" {
		return c.NickName
	}
	return c.Username
}

// Account is one row of accounts.list.
type Account struct {
	Account      string
	Wxid         string
	Path         string
	LastActivity float64
	Active       bool
}

// Settings mirrors the sidecar settings.json document.
type Settings struct {
	SilkdecPath string `json:"silkdec_path"`
	Theme       string `json:"theme"`
	LastAccount string `json:"last_account"`
}

// AppStatus is the merged app.status / keys.status view.
type AppStatus struct {
	Version         string
	Python          string
	Platform        string
	Account         string
	Wxid            string
	NickName        string
	DBDir           string
	CacheDir        string
	Ready           bool
	KeysTotal       int
	KeysValid       int
	KeysReady       bool
	ImageKey        bool
	SearchAvailable bool
	SearchReady     bool
	SearchIndexed   int
	SearchReason    string
	SearchBuilding  bool
	SearchLastBuild string
	SearchPath      string
	KeysMissing     []string
	ListenerRunning bool
	ListenerChats   []string
	ListenerAll     bool
	ListenerEvery   float64
	Error           string
}

// KeyStatus is keys.status.
type KeyStatus struct {
	Account    string
	Total      int
	Valid      int
	Ready      bool
	Missing    []string
	ImageKey   bool
	Error      string
	Silkdec    string
	ImageError string
}

// MediaFetchResult is media.fetch.
type MediaFetchResult struct {
	Chat   string
	Kind   string
	Found  bool
	Path   string
	Reason string
}

// ExportResult is export.run.
type ExportResult struct {
	Path   string
	Count  int
	Chat   string
	Format string
}

// --- tolerant JSON helpers -------------------------------------------------

func itoa(n int64) string {
	if n == 0 {
		return "0"
	}
	neg := n < 0
	if neg {
		n = -n
	}
	var buf [24]byte
	i := len(buf)
	for n > 0 {
		i--
		buf[i] = byte('0' + n%10)
		n /= 10
	}
	if neg {
		i--
		buf[i] = '-'
	}
	return string(buf[i:])
}

func toMap(v any) map[string]any {
	if m, ok := v.(map[string]any); ok {
		return m
	}
	return nil
}

func toSlice(v any) []any {
	if s, ok := v.([]any); ok {
		return s
	}
	return nil
}

func toMapSlice(v any) []map[string]any {
	arr := toSlice(v)
	if arr == nil {
		return nil
	}
	out := make([]map[string]any, 0, len(arr))
	for _, it := range arr {
		if m := toMap(it); m != nil {
			out = append(out, m)
		}
	}
	return out
}

func field(m map[string]any, keys ...string) (any, bool) {
	for _, k := range keys {
		if v, ok := m[k]; ok && v != nil {
			return v, true
		}
	}
	return nil, false
}

func strField(m map[string]any, keys ...string) string {
	v, ok := field(m, keys...)
	if !ok {
		return ""
	}
	switch t := v.(type) {
	case string:
		return t
	case json.Number:
		return t.String()
	case float64:
		return trimFloat(t)
	case bool:
		if t {
			return "true"
		}
		return "false"
	}
	return ""
}

func trimFloat(f float64) string {
	if f == float64(int64(f)) {
		return itoa(int64(f))
	}
	b, _ := json.Marshal(f)
	return string(b)
}

func intField(m map[string]any, keys ...string) int64 {
	v, ok := field(m, keys...)
	if !ok {
		return 0
	}
	switch t := v.(type) {
	case json.Number:
		if i, err := t.Int64(); err == nil {
			return i
		}
		if f, err := t.Float64(); err == nil {
			return int64(f)
		}
	case float64:
		return int64(t)
	case int:
		return int64(t)
	case int64:
		return t
	case string:
		var n int64
		for i := 0; i < len(t); i++ {
			if t[i] < '0' || t[i] > '9' {
				return 0
			}
			n = n*10 + int64(t[i]-'0')
		}
		return n
	case bool:
		if t {
			return 1
		}
	}
	return 0
}

func floatField(m map[string]any, keys ...string) float64 {
	v, ok := field(m, keys...)
	if !ok {
		return 0
	}
	switch t := v.(type) {
	case json.Number:
		f, _ := t.Float64()
		return f
	case float64:
		return t
	case int64:
		return float64(t)
	case int:
		return float64(t)
	}
	return 0
}

func boolField(m map[string]any, keys ...string) (bool, bool) {
	v, ok := field(m, keys...)
	if !ok {
		return false, false
	}
	switch t := v.(type) {
	case bool:
		return t, true
	case string:
		return t == "true" || t == "1" || t == "yes", true
	case json.Number:
		i, _ := t.Int64()
		return i != 0, true
	case float64:
		return t != 0, true
	}
	return false, false
}

func stringSliceField(m map[string]any, keys ...string) []string {
	v, ok := field(m, keys...)
	if !ok {
		return nil
	}
	arr := toSlice(v)
	if arr == nil {
		return nil
	}
	out := make([]string, 0, len(arr))
	for _, it := range arr {
		switch t := it.(type) {
		case string:
			out = append(out, t)
		case map[string]any:
			if s := strField(t, "username", "name", "nickname", "nick_name", "content"); s != "" {
				out = append(out, s)
			}
		}
	}
	return out
}

// pageData is the decoded shape shared by paged RPC results:
// {items, has_more, next_offset} (also accepts bare arrays).
type pageData struct {
	Items      []map[string]any
	HasMore    *bool
	NextOff    *int
	NextCursor []any
	Total      int
	HasTotal   bool
	Raw        map[string]any
}

func decodePage(raw json.RawMessage, itemKeys ...string) pageData {
	var out pageData
	trim := strings.TrimSpace(string(raw))
	if trim == "" || trim == "null" {
		return out
	}
	var anyVal any
	dec := json.NewDecoder(strings.NewReader(trim))
	dec.UseNumber()
	if err := dec.Decode(&anyVal); err != nil {
		return out
	}
	if arr := toSlice(anyVal); arr != nil {
		out.Items = toMapSlice(anyVal)
		return out
	}
	obj := toMap(anyVal)
	if obj == nil {
		return out
	}
	out.Raw = obj
	keys := append([]string{"items"}, itemKeys...)
	for _, k := range keys {
		if v, ok := obj[k]; ok {
			if arr := toSlice(v); arr != nil {
				out.Items = toMapSlice(arr)
				break
			}
		}
	}
	if hm, ok := boolField(obj, "has_more", "hasMore"); ok {
		out.HasMore = &hm
	}
	if _, ok := field(obj, "next_offset", "nextOffset"); ok {
		n := int(intField(obj, "next_offset", "nextOffset"))
		out.NextOff = &n
	}
	if v, ok := field(obj, "next_cursor", "nextCursor"); ok {
		if arr := toSlice(v); len(arr) == 3 {
			out.NextCursor = arr
		}
	}
	if _, ok := field(obj, "total", "total_count"); ok {
		out.Total = int(intField(obj, "total", "total_count"))
		out.HasTotal = true
	}
	return out
}

func decodeObject(raw json.RawMessage) map[string]any {
	trim := strings.TrimSpace(string(raw))
	if trim == "" || trim == "null" {
		return nil
	}
	var anyVal any
	dec := json.NewDecoder(strings.NewReader(trim))
	dec.UseNumber()
	if err := dec.Decode(&anyVal); err != nil {
		return nil
	}
	return toMap(anyVal)
}

// --- normalisers -----------------------------------------------------------

func normalizeChats(items []map[string]any) []Chat {
	out := make([]Chat, 0, len(items))
	seen := make(map[string]bool, len(items))
	for _, it := range items {
		username := strField(it, "username", "chat", "wxid", "id", "user_name")
		if username == "" || seen[username] {
			continue
		}
		seen[username] = true
		name := strField(it, "name", "nick_name", "nickname", "remark", "display_name")
		if name == "" {
			name = username
		}
		out = append(out, Chat{
			Username:   username,
			Name:       name,
			Unread:     int(intField(it, "unread", "unread_count", "unreadCount")),
			Summary:    strField(it, "summary", "last_message", "preview", "content"),
			LastTime:   normalizeUnix(intField(it, "last_time", "last_timestamp", "timestamp", "time", "sort_timestamp")),
			LastSender: strField(it, "last_sender", "last_sender_name", "sender"),
		})
	}
	return out
}

func normalizeUnix(v int64) int64 {
	if v > 1e12 {
		return v / 1000
	}
	return v
}

func normalizeMessages(items []map[string]any) []Message {
	out := make([]Message, 0, len(items))
	for _, it := range items {
		msgType := strField(it, "type", "type_name", "msg_type", "local_type")
		content := strField(it, "content", "text", "message_content", "summary")
		m := Message{
			LocalID:    intField(it, "local_id", "localId", "id"),
			ServerID:   intField(it, "server_id", "serverId"),
			Seq:        intField(it, "sort_seq", "seq", "sequence"),
			Shard:      strField(it, "shard", "db", "shard_name"),
			Chat:       strField(it, "chat", "username", "talker"),
			Sender:     strField(it, "sender_username", "sender", "from_username", "from"),
			SenderName: strField(it, "sender_name", "sender_nickname", "from_nickname", "nickname", "display_name"),
			SenderID:   intField(it, "sender_id", "real_sender_id"),
			Time:       normalizeUnix(intField(it, "create_time", "time", "timestamp")),
			Type:       msgType,
			Content:    content,
		}
		if m.SenderName == "" {
			m.SenderName = m.Sender
		}
		if self, ok := boolField(it, "is_self", "self", "self_sent"); ok {
			m.IsSelf = self
		}
		m.Kind = classifyMessage(msgType, content)
		if m.Type == "" {
			m.Type = kindLabel(m.Kind)
		}
		m.Display = formatMessageContent(m.Kind, content)
		out = append(out, m)
	}
	return out
}

// classifyMessage maps the WeChat type label (Chinese name or numeric code) and
// content placeholder onto a display kind.
func classifyMessage(typeName, content string) string {
	t := strings.ToLower(strings.TrimSpace(typeName))
	switch t {
	case "文本", "text", "1":
		return "text"
	case "图片", "image", "3":
		return "image"
	case "语音", "voice", "audio", "34":
		return "voice"
	case "视频", "video", "43":
		return "video"
	case "文件", "file", "49":
		return "file"
	case "表情", "emoji", "sticker", "47":
		return "emoji"
	case "链接", "link", "url":
		return "link"
	case "引用", "quote", "reply":
		return "quote"
	case "系统", "system", "10000", "10002":
		return "system"
	case "合并转发", "转发", "forward":
		return "forward"
	}
	lc := strings.ToLower(typeName)
	switch {
	case strings.Contains(lc, "图片"), strings.Contains(lc, "image"):
		return "image"
	case strings.Contains(lc, "语音"), strings.Contains(lc, "voice"), strings.Contains(lc, "audio"):
		return "voice"
	case strings.Contains(lc, "视频"), strings.Contains(lc, "video"):
		return "video"
	case strings.Contains(lc, "文件"), strings.Contains(lc, "file"):
		return "file"
	case strings.Contains(lc, "转发"), strings.Contains(lc, "forward"):
		return "forward"
	case strings.Contains(lc, "表情"), strings.Contains(lc, "emoji"), strings.Contains(lc, "sticker"):
		return "emoji"
	case strings.Contains(lc, "系统"), strings.Contains(lc, "system"):
		return "system"
	case strings.Contains(lc, "文本"), strings.Contains(lc, "text"):
		return "text"
	}
	// Fall back to content placeholders such as "[图片]" when type is unknown.
	c := strings.TrimSpace(content)
	switch {
	case strings.HasPrefix(c, "[图片"), strings.HasPrefix(c, "[image"):
		return "image"
	case strings.HasPrefix(c, "[语音"), strings.HasPrefix(c, "[voice"):
		return "voice"
	case strings.HasPrefix(c, "[视频"), strings.HasPrefix(c, "[video"):
		return "video"
	case strings.HasPrefix(c, "[文件"), strings.HasPrefix(c, "[file"):
		return "file"
	case strings.HasPrefix(c, "[表情"), strings.HasPrefix(c, "[emoji"), strings.HasPrefix(c, "[动画表情"):
		return "emoji"
	}
	return "text"
}

var (
	reCData   = regexp.MustCompile(`(?s)<!\[CDATA\[(.*?)\]\]>`)
	reTagText = regexp.MustCompile(`(?s)<(?:title|des|content|template|plain|text)>(.*?)</(?:title|des|content|template|plain|text)>`)
	reAnyTag  = regexp.MustCompile(`(?s)<[^>]+>`)
	reSpaces  = regexp.MustCompile(`\s+`)
)

// formatMessageContent turns raw WeChat XML payloads (image/file/link/system/
// quote etc.) into a short readable line; plain text is returned as-is.
func formatMessageContent(kind, content string) string {
	c := strings.TrimSpace(content)
	if c == "" {
		return "[" + kindLabel(kind) + "]"
	}
	if !strings.HasPrefix(c, "<?xml") && !strings.HasPrefix(c, "<msg") &&
		!strings.HasPrefix(c, "<sysmsg") && !strings.Contains(c, "<msg>") {
		return c
	}
	switch kind {
	case "image", "voice", "video", "emoji":
		return "[" + kindLabel(kind) + "]"
	}
	// Prefer a human title/description inside CDATA or common tags.
	var parts []string
	for _, m := range reTagText.FindAllStringSubmatch(c, 3) {
		t := strings.TrimSpace(html.UnescapeString(m[1]))
		if t != "" && !strings.HasPrefix(t, "<") {
			parts = append(parts, t)
		}
	}
	if len(parts) == 0 {
		// Strip CDATA wrappers then tags, keeping visible text.
		plain := reCData.ReplaceAllString(c, "$1")
		plain = reAnyTag.ReplaceAllString(plain, " ")
		plain = html.UnescapeString(plain)
		plain = strings.TrimSpace(reSpaces.ReplaceAllString(plain, " "))
		if plain != "" {
			parts = append(parts, plain)
		}
	}
	if len(parts) == 0 {
		return "[" + kindLabel(kind) + "]"
	}
	text := strings.Join(parts, " · ")
	if r := []rune(text); len(r) > 600 {
		text = string(r[:600]) + "…"
	}
	label := kindLabel(kind)
	if kind == "text" || kind == "system" {
		return text
	}
	return "[" + label + "] " + text
}

func kindLabel(kind string) string {
	switch kind {
	case "text":
		return "文本"
	case "image":
		return "图片"
	case "voice":
		return "语音"
	case "video":
		return "视频"
	case "file":
		return "文件"
	case "forward":
		return "转发"
	case "emoji":
		return "表情"
	case "link":
		return "链接"
	case "quote":
		return "引用"
	case "system":
		return "系统"
	}
	return "消息"
}

func normalizeMoments(items []map[string]any) []Moment {
	out := make([]Moment, 0, len(items))
	for _, it := range items {
		m := Moment{
			ID:         strField(it, "id", "tid", "feed_id"),
			Username:   strField(it, "username", "user_name"),
			Nickname:   strField(it, "nickname", "nick_name", "name"),
			Text:       strField(it, "text", "content"),
			Location:   strField(it, "location", "poi"),
			CreateTime: normalizeUnix(intField(it, "create_time", "time", "timestamp")),
		}
		if m.Nickname == "" {
			m.Nickname = m.Username
		}
		if v, ok := field(it, "images"); ok {
			arr := toSlice(v)
			m.ImageCount = len(arr)
			for _, img := range arr {
				switch t := img.(type) {
				case string:
					m.Images = append(m.Images, t)
				case map[string]any:
					if s := strField(t, "url", "thumb", "md5", "path"); s != "" {
						m.Images = append(m.Images, s)
					}
				}
			}
		}
		if v, ok := field(it, "videos"); ok {
			arr := toSlice(v)
			m.VideoCount = len(arr)
			for _, vid := range arr {
				switch t := vid.(type) {
				case string:
					m.Videos = append(m.Videos, t)
				case map[string]any:
					if s := strField(t, "url", "thumb", "md5", "path"); s != "" {
						m.Videos = append(m.Videos, s)
					}
				}
			}
		}
		if v, ok := field(it, "likes"); ok {
			arr := toSlice(v)
			m.LikeCount = len(arr)
			for _, lk := range arr {
				switch t := lk.(type) {
				case string:
					m.Likes = append(m.Likes, t)
				case map[string]any:
					if s := strField(t, "nickname", "nick_name", "username", "name"); s != "" {
						m.Likes = append(m.Likes, s)
					}
				}
			}
		}
		if v, ok := field(it, "comments"); ok {
			arr := toSlice(v)
			m.CommentCount = len(arr)
			for _, cm := range arr {
				switch t := cm.(type) {
				case string:
					m.Comments = append(m.Comments, t)
				case map[string]any:
					who := strField(t, "nickname", "nick_name", "username", "name")
					body := strField(t, "content", "text")
					if who != "" && body != "" {
						m.Comments = append(m.Comments, who+"："+body)
					} else if body != "" {
						m.Comments = append(m.Comments, body)
					}
				}
			}
		}
		if m.ID == "" {
			m.ID = m.Username + ":" + itoa(m.CreateTime) + ":" + m.Text
		}
		out = append(out, m)
	}
	return out
}

func normalizeInteractions(items []map[string]any) []Interaction {
	out := make([]Interaction, 0, len(items))
	for _, it := range items {
		in := Interaction{
			LocalID:    intField(it, "local_id", "id"),
			CreateTime: normalizeUnix(intField(it, "create_time", "time")),
			Type:       int(intField(it, "type")),
			FeedID:     strField(it, "feed_id", "tid"),
			FromName:   strField(it, "from_nickname", "from_username"),
			ToName:     strField(it, "to_nickname", "to_username"),
			Content:    strField(it, "content"),
		}
		if in.Type == 1 && in.Content == "" {
			in.Content = "赞"
		}
		if unread, ok := boolField(it, "unread"); ok {
			in.Unread = unread
		}
		out = append(out, in)
	}
	return out
}

func normalizeSearchHits(items []map[string]any) []SearchHit {
	out := make([]SearchHit, 0, len(items))
	for _, it := range items {
		out = append(out, SearchHit{
			Chat:       strField(it, "chat", "username", "chat_username"),
			ChatName:   strField(it, "chat_name", "name"),
			LocalID:    intField(it, "local_id", "id"),
			Shard:      strField(it, "shard"),
			Type:       strField(it, "type", "type_name"),
			Sender:     strField(it, "sender", "sender_username"),
			CreateTime: normalizeUnix(intField(it, "create_time", "time")),
			Snippet:    strField(it, "snippet", "content", "text"),
		})
	}
	return out
}

func normalizeContacts(items []map[string]any) []Contact {
	out := make([]Contact, 0, len(items))
	for _, it := range items {
		c := Contact{
			Username: strField(it, "username", "wxid", "id"),
			NickName: strField(it, "nick_name", "nickname"),
			Remark:   strField(it, "remark"),
			Name:     strField(it, "name"),
		}
		if c.Username == "" {
			continue
		}
		out = append(out, c)
	}
	return out
}

func normalizeAccounts(items []map[string]any, active string) []Account {
	out := make([]Account, 0, len(items))
	for _, it := range items {
		a := Account{
			Account:      strField(it, "account", "username", "wxid"),
			Wxid:         strField(it, "wxid", "username"),
			Path:         strField(it, "path"),
			LastActivity: floatField(it, "last_activity"),
		}
		if b, ok := boolField(it, "active"); ok {
			a.Active = b
		}
		if active != "" && a.Account == active {
			a.Active = true
		}
		out = append(out, a)
	}
	return out
}

func normalizeSettings(raw json.RawMessage) (Settings, string) {
	var out Settings
	obj := decodeObject(raw)
	if obj == nil {
		return out, ""
	}
	path := strField(obj, "path")
	if nested, ok := field(obj, "settings"); ok {
		if m := toMap(nested); m != nil {
			obj = m
		}
	}
	out.SilkdecPath = strField(obj, "silkdec_path")
	out.Theme = strField(obj, "theme")
	out.LastAccount = strField(obj, "last_account")
	return out, path
}

// applyStatus merges app.status into s.
func applyAppStatus(s *AppStatus, obj map[string]any) {
	if obj == nil {
		return
	}
	if v := strField(obj, "version"); v != "" {
		s.Version = v
	}
	if v := strField(obj, "python"); v != "" {
		s.Python = v
	}
	if v := strField(obj, "platform"); v != "" {
		s.Platform = v
	}
	if v := strField(obj, "account"); v != "" {
		s.Account = v
	}
	if v := strField(obj, "wxid"); v != "" {
		s.Wxid = v
	}
	if v := strField(obj, "nick_name"); v != "" {
		s.NickName = v
	}
	if v := strField(obj, "db_dir", "data_dir"); v != "" {
		s.DBDir = v
	}
	if v := strField(obj, "cache_dir", "media_cache_dir"); v != "" {
		s.CacheDir = v
	}
	if b, ok := boolField(obj, "ready"); ok {
		s.Ready = b
	}
	if b, ok := boolField(obj, "image_key"); ok {
		s.ImageKey = b
	}
	if keys, ok := field(obj, "keys"); ok {
		if km := toMap(keys); km != nil {
			s.KeysTotal = int(intField(km, "total"))
			s.KeysValid = int(intField(km, "valid"))
			if b, ok := boolField(km, "ready"); ok {
				s.KeysReady = b
			}
		}
	}
	if b, ok := boolField(obj, "keys_ready"); ok {
		s.KeysReady = b
	}
	if sr, ok := field(obj, "search"); ok {
		if sm := toMap(sr); sm != nil {
			applySearchStatus(s, sm)
		}
	}
	if lr, ok := field(obj, "listener"); ok {
		if lm := toMap(lr); lm != nil {
			applyListenerStatus(s, lm)
		}
	}
	if v := strField(obj, "error"); v != "" {
		s.Error = v
	}
}

func applySearchStatus(s *AppStatus, m map[string]any) {
	if m == nil {
		return
	}
	if b, ok := boolField(m, "available"); ok {
		s.SearchAvailable = b
	}
	if b, ok := boolField(m, "ready"); ok {
		s.SearchReady = b
	}
	if _, ok := field(m, "indexed", "count"); ok {
		s.SearchIndexed = int(intField(m, "indexed", "count"))
	}
	if b, ok := boolField(m, "building"); ok {
		s.SearchBuilding = b
	}
	if v := strField(m, "reason"); v != "" {
		s.SearchReason = v
	}
	if v := strField(m, "last_build"); v != "" {
		s.SearchLastBuild = v
	}
	if v := strField(m, "path"); v != "" {
		s.SearchPath = v
	}
}

func applyListenerStatus(s *AppStatus, m map[string]any) {
	if m == nil {
		return
	}
	if b, ok := boolField(m, "running"); ok {
		s.ListenerRunning = b
	}
	if b, ok := boolField(m, "all"); ok {
		s.ListenerAll = b
	}
	if v, ok := field(m, "interval"); ok {
		_ = v
		s.ListenerEvery = floatField(m, "interval")
	}
	if chats := stringSliceField(m, "chats"); chats != nil {
		s.ListenerChats = chats
	}
}

func applyKeysStatus(s *AppStatus, k *KeyStatus, obj map[string]any) {
	if obj == nil {
		return
	}
	if v := strField(obj, "account"); v != "" {
		k.Account = v
	}
	if _, ok := field(obj, "total"); ok {
		k.Total = int(intField(obj, "total"))
	}
	if _, ok := field(obj, "valid"); ok {
		k.Valid = int(intField(obj, "valid"))
	}
	if b, ok := boolField(obj, "ready"); ok {
		k.Ready = b
	}
	if b, ok := boolField(obj, "image_key"); ok {
		k.ImageKey = b
	}
	if v := strField(obj, "error"); v != "" {
		k.Error = v
	}
	if v := strField(obj, "silkdec_path"); v != "" {
		k.Silkdec = v
	}
	if v, ok := field(obj, "missing"); ok {
		k.Missing = stringSliceField(obj, "missing")
		_ = v
	}
	if v, ok := field(obj, "image_error"); ok {
		if str, ok := v.(string); ok {
			k.ImageError = str
		}
	}
	s.KeysTotal = k.Total
	s.KeysValid = k.Valid
	s.KeysReady = k.Ready
	s.ImageKey = k.ImageKey
	s.KeysMissing = k.Missing
}

// --- timeline store --------------------------------------------------------

const (
	maxTimelineRows  = 2000
	maxCachedChats   = 8
	defaultPageLimit = 50
)

// ChatTimeline is the bounded, paginated message cache for one chat. Rows are
// kept oldest-first (the order the timeline paints them).
type ChatTimeline struct {
	Chat       string
	Rows       []Message
	NextOffset int
	NextCursor []any
	HasMore    bool
	Loaded     bool
	Loading    bool
	Err        string
}

// TimelineStore holds bounded per-chat timelines with simple LRU eviction.
type TimelineStore struct {
	chats    map[string]*ChatTimeline
	order    []string // most recently used last
	maxRows  int
	maxChats int
}

func NewTimelineStore() *TimelineStore {
	return &TimelineStore{
		chats:    make(map[string]*ChatTimeline),
		maxRows:  maxTimelineRows,
		maxChats: maxCachedChats,
	}
}

// Get returns the timeline for chat, creating and touching it as needed.
func (s *TimelineStore) Get(chat string) *ChatTimeline {
	tl, ok := s.chats[chat]
	if !ok {
		tl = &ChatTimeline{Chat: chat, HasMore: true}
		s.chats[chat] = tl
	}
	s.touch(chat)
	s.evict()
	return tl
}

// Peek returns the timeline for chat without creating it.
func (s *TimelineStore) Peek(chat string) *ChatTimeline {
	return s.chats[chat]
}

func (s *TimelineStore) touch(chat string) {
	for i, name := range s.order {
		if name == chat {
			s.order = append(s.order[:i], s.order[i+1:]...)
			break
		}
	}
	s.order = append(s.order, chat)
}

func (s *TimelineStore) evict() {
	for len(s.order) > s.maxChats {
		oldest := s.order[0]
		s.order = s.order[1:]
		delete(s.chats, oldest)
	}
}

// Reset clears a chat's rows so the next page starts from offset 0.
func (s *TimelineStore) Reset(chat string) *ChatTimeline {
	tl := s.Get(chat)
	tl.Rows = nil
	tl.NextOffset = 0
	tl.NextCursor = nil
	tl.HasMore = true
	tl.Loaded = false
	tl.Loading = false
	tl.Err = ""
	return tl
}

// ApplyPage merges one server page into chat's timeline. incoming is expected
// in the server's newest-first order; it is normalised to oldest-first and
// prepended when offset > 0. The store stays bounded by maxRows, trimming the
// oldest rows, while NextOffset keeps tracking the server-side position.
func (s *TimelineStore) ApplyPage(chat string, incoming []Message, offset, limit int, hasMore *bool) *ChatTimeline {
	tl := s.Get(chat)
	asc := chronological(incoming)
	if offset <= 0 && len(tl.Rows) == 0 {
		tl.Rows = append(tl.Rows[:0], asc...)
	} else if offset <= 0 {
		// A refresh page replaces the cached window.
		tl.Rows = append(tl.Rows[:0], asc...)
	} else {
		// Prepend older rows, skipping duplicates already held.
		seen := make(map[string]struct{}, len(tl.Rows))
		for _, m := range tl.Rows {
			seen[m.Key()] = struct{}{}
		}
		add := make([]Message, 0, len(asc))
		for _, m := range asc {
			if _, dup := seen[m.Key()]; dup {
				continue
			}
			seen[m.Key()] = struct{}{}
			add = append(add, m)
		}
		rows := make([]Message, 0, len(add)+len(tl.Rows))
		rows = append(rows, add...)
		rows = append(rows, tl.Rows...)
		tl.Rows = rows
	}
	if n := len(tl.Rows); n > s.maxRows {
		trimmed := make([]Message, s.maxRows)
		copy(trimmed, tl.Rows[n-s.maxRows:])
		tl.Rows = trimmed
	}
	tl.NextOffset = offset + len(incoming)
	if tl.NextOffset < len(tl.Rows) {
		tl.NextOffset = len(tl.Rows)
	}
	if hasMore != nil {
		tl.HasMore = *hasMore
	} else if limit > 0 {
		tl.HasMore = len(incoming) >= limit
	}
	tl.Loaded = true
	tl.Loading = false
	tl.Err = ""
	return tl
}

// SetError records a failed page load without discarding cached rows.
func (s *TimelineStore) SetError(chat, msg string) *ChatTimeline {
	tl := s.Get(chat)
	tl.Loading = false
	tl.Err = msg
	return tl
}

// chronological turns a server page (newest-first by contract) into the
// oldest-first order the timeline paints. It detects a page already ascending
// (by sort_seq, then create_time, then local_id) so either order is safe.
func chronological(incoming []Message) []Message {
	if len(incoming) < 2 {
		return incoming
	}
	if isAscending(incoming) {
		out := make([]Message, len(incoming))
		copy(out, incoming)
		return out
	}
	out := make([]Message, len(incoming))
	for i, m := range incoming {
		out[len(incoming)-1-i] = m
	}
	return out
}

func isAscending(msgs []Message) bool {
	// Prefer sort_seq when present on any message.
	hasSeq := false
	for _, m := range msgs {
		if m.Seq != 0 {
			hasSeq = true
			break
		}
	}
	if hasSeq {
		for i := 1; i < len(msgs); i++ {
			if msgs[i].Seq < msgs[i-1].Seq {
				return false
			}
		}
		return true
	}
	hasTime := false
	for _, m := range msgs {
		if m.Time != 0 {
			hasTime = true
			break
		}
	}
	if hasTime {
		for i := 1; i < len(msgs); i++ {
			if msgs[i].Time < msgs[i-1].Time {
				return false
			}
		}
		return true
	}
	for i := 1; i < len(msgs); i++ {
		if msgs[i].LocalID < msgs[i-1].LocalID {
			return false
		}
	}
	return true
}

// --- chats filter ----------------------------------------------------------

// filterChats returns indices into chats matching query (case-insensitive
// substring over name, username and summary). An empty query returns all.
func filterChats(chats []Chat, query string) []int {
	q := strings.ToLower(strings.TrimSpace(query))
	out := make([]int, 0, len(chats))
	for i, c := range chats {
		if q == "" ||
			strings.Contains(strings.ToLower(c.Name), q) ||
			strings.Contains(strings.ToLower(c.Username), q) ||
			strings.Contains(strings.ToLower(c.Summary), q) {
			out = append(out, i)
		}
	}
	return out
}

// formatTimestamp formats unix seconds as a compact local timestamp.
func formatTimestamp(sec int64) string {
	if sec <= 0 {
		return ""
	}
	t := time.Unix(sec, 0)
	now := time.Now()
	if t.Year() == now.Year() && t.YearDay() == now.YearDay() {
		return t.Format("15:04")
	}
	if t.Year() == now.Year() {
		return t.Format("01-02 15:04")
	}
	return t.Format("2006-01-02 15:04")
}

// truncate shortens s to at most max runes, appending an ellipsis when cut.
func truncate(s string, max int) string {
	if max <= 0 || utf8.RuneCountInString(s) <= max {
		return s
	}
	r := []rune(s)
	if max == 1 {
		return "…"
	}
	return string(r[:max-1]) + "…"
}

// sortSearchHits orders hits newest-first (stable) for deterministic display.
func sortSearchHits(hits []SearchHit) {
	sort.SliceStable(hits, func(i, j int) bool { return hits[i].CreateTime > hits[j].CreateTime })
}

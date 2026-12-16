package main

import (
	"fmt"
	"strings"

	"github.com/vivaui/viva/ui"
)

const (
	railChats = iota
	railMoments
	railSettings
)

// page declares the whole window on every paint. It only reads model fields;
// background work hands results over through the Invalidator.
func (m *appModel) page(c ui.C) {
	m.syncSearchInput()
	if !m.started {
		m.started = true
		go m.boot()
	}
	theme := c.Theme()
	width := c.Bounds().Width

	ui.Column(c).Fill().Background(theme.Background).Children(func() {
		m.topBar(c)

		if m.connected && m.statusLoaded && !m.status.KeysReady && m.status.Error == "" {
			m.warningBanner(c, "数据库密钥尚未就绪：会话和消息可能无法读取。可在“设置”中提取密钥。")
		}
		if m.sidecarErr != "" && m.connected {
			m.warningBanner(c, "Sidecar 提示："+m.sidecarErr)
		}

		ui.Row(c).Fill().Children(func() {
			m.rail(c)
			switch m.tab {
			case railChats:
				if m.connected || m.booting {
					m.chatsPane(c)
					ui.Splitter(c, &m.splitChats).Mins(210, 320).Label("调整会话列表宽度")
				}
				m.centerPane(c)
				if width >= 1040 && m.selectedChat != "" && !m.searchActive {
					ui.Column(c).Width(300).Background(theme.Card).Border(1, theme.Border).Children(func() {
						m.inspector(c)
					})
				}
			case railMoments:
				m.momentsPane(c)
			case railSettings:
				m.settingsPane(c)
			}
		})
		m.keysModalView(c)
	})
}

func (m *appModel) topBar(c ui.C) {
	theme := c.Theme()
	ui.Row(c).FillWidth().PadX(14).PadY(9).Gap(10).Items(ui.Center).Background(theme.Card).Border(1, theme.Border).Children(func() {
		ui.Text(c, "wechatauto").FontSize(15).Bold()
		ui.Badge(c, "只读")

		connText, connColor := "连接中…", theme.MutedForeground
		if m.connected {
			connText, connColor = "已连接", theme.Success
		} else if m.sidecarErr != "" {
			connText, connColor = "未连接", theme.Danger
		}
		ui.Text(c, connText).FontSize(12).Color(connColor)

		if m.status.Account != "" {
			label := m.status.Account
			if m.status.NickName != "" {
				label += "（" + m.status.NickName + "）"
			}
			ui.Text(c, label).FontSize(12).Muted().Ellipsis().MaxWidth(220)
		}

		keyText, keyColor := "密钥检查中…", theme.MutedForeground
		if m.statusLoaded {
			keyText, keyColor = "密钥缺失", theme.Danger
			if m.status.KeysReady {
				keyText, keyColor = fmt.Sprintf("密钥就绪 %d/%d", m.status.KeysValid, m.status.KeysTotal), theme.Success
			}
		}
		ui.Text(c, keyText).FontSize(12).Color(keyColor)

		imgText, imgColor := "图片密钥检查中…", theme.MutedForeground
		if m.statusLoaded {
			imgText, imgColor = "图片密钥缺失", theme.Danger
			if m.status.ImageKey {
				imgText, imgColor = "图片密钥就绪", theme.Success
			}
		}
		ui.Text(c, imgText).FontSize(12).Color(imgColor)

		if m.status.Version != "" {
			ui.Text(c, "v"+m.status.Version).FontSize(11).Muted().Mono()
		}
		if m.notice != "" {
			ui.Text(c, m.notice).FontSize(11).Muted().Ellipsis().MaxWidth(180)
		}

		ui.Spacer(c)

		ui.TextField(c, &m.searchText, "搜索消息和联系人", "搜索消息 / 联系人（防抖 250ms）").Width(300)
		if m.searchText != "" {
			if ui.Button(c, "清除").Ghost().Small().Clicked() {
				m.searchText = ""
				m.clearSearch()
			}
		}
		if ui.Button(c, "刷新").Outline().Small().Clicked() {
			m.refreshAll()
		}
	})
}

func (m *appModel) warningBanner(c ui.C, text string) {
	theme := c.Theme()
	ui.Row(c).FillWidth().PadX(16).PadY(7).Gap(10).Items(ui.Center).Background(theme.Muted).Children(func() {
		ui.Text(c, "⚠").Color(theme.WarningColor())
		ui.Text(c, text).FontSize(12).Grow(1).Ellipsis()
		if ui.Button(c, "打开设置").Small().Outline().Clicked() {
			m.tab = railSettings
		}
		if ui.Button(c, "提取密钥").Small().Outline().Clicked() {
			m.keysModal = true
		}
	})
}

func (m *appModel) setRail(index int) {
	if m.tab == index {
		return
	}
	m.tab = index
	switch index {
	case railMoments:
		if !m.momentsLoaded && !m.momentsLoading {
			m.loadMoments(true)
		}
	case railSettings:
		if m.connected && m.client.Running() {
			m.refreshStatus()
		}
	}
}

func (m *appModel) rail(c ui.C) {
	theme := c.Theme()
	ui.Column(c).Width(74).PadY(10).Gap(4).Items(ui.Center).Background(theme.Card).Border(1, theme.Border).Children(func() {
		item := func(index int, label string) {
			text := label
			if m.tab == index {
				text = "● " + label
			}
			b := ui.Button(c, text).Ghost().Width(64)
			if m.tab == index {
				b.Outline()
			}
			if b.Clicked() {
				m.setRail(index)
			}
		}
		item(railChats, "会话")
		item(railMoments, "朋友圈")
		item(railSettings, "设置")
		ui.Divider(c)
		// Reserved slot for the listener feature; shown inert so the layout
		// already has its place.
		ui.Button(c, "监听").Ghost().Width(64).Disabled(true).Tooltip("监听功能即将推出（保留位置）")
	})
}

func (m *appModel) chatsPane(c ui.C) {
	theme := c.Theme()
	ui.Column(c).Width(m.splitChats.Pos).Background(theme.Card).Children(func() {
		ui.Row(c).FillWidth().PadX(12).PadY(9).Gap(8).Items(ui.Center).Children(func() {
			ui.Text(c, "会话").FontSize(13).Bold()
			ui.Text(c, fmt.Sprintf("%d", len(m.chatFiltered))).FontSize(11).Muted().Mono()
			if m.chatLoading {
				ui.Spinner(c)
			}
			ui.Spacer(c)
			if ui.Button(c, "刷新").Ghost().Small().Clicked() {
				m.refreshChats(true)
			}
		})
		if m.chatErr != "" {
			ui.Text(c, truncate(m.chatErr, 80)).FontSize(11).Color(theme.Danger).PadX(12).PadY(4)
		}
		ui.Divider(c)
		if len(m.chatFiltered) == 0 {
			msg := "暂无会话"
			if m.chatLoading {
				msg = "正在加载会话…"
			} else if m.chatQuery != "" {
				msg = "没有匹配的会话"
			}
			ui.Text(c, msg).FontSize(12).Muted().Pad(16)
			return
		}
		ui.List(c, &m.chatList, len(m.chatFiltered), m.chatRow).Label("会话列表").Grow(1)
		if m.chatList.Changed() {
			if sel := m.chatList.Selected(); sel >= 0 && sel < len(m.chatFiltered) {
				chat := m.chats[m.chatFiltered[sel]]
				if chat.Username != m.selectedChat {
					m.openChat(chat.Username)
				}
			}
		}
	})
}

func (m *appModel) chatRow(r ui.ListRow) {
	theme := r.C.Theme()
	if r.Index < 0 || r.Index >= len(m.chatFiltered) {
		return
	}
	chat := m.chats[m.chatFiltered[r.Index]]
	selected := chat.Username == m.selectedChat
	r.Element.PadY(9).PadX(12).Gap(6).Hover(ui.Look{}.Background(theme.Hover))
	if selected {
		r.Element.Background(theme.Hover)
	}
	ui.Column(r.C).Grow(1).MinWidth(0).Shrink(1).Gap(3).Children(func() {
		ui.Row(r.C).FillWidth().Gap(6).Items(ui.Center).Children(func() {
			ui.Text(r.C, chat.DisplayName()).FontSize(13).Bold().Ellipsis().Grow(1)
			if chat.LastTime > 0 {
				ui.Text(r.C, formatTimestamp(chat.LastTime)).FontSize(10).Muted().Mono()
			}
			if chat.Unread > 0 {
				ui.Badge(r.C, fmt.Sprintf("%d", chat.Unread))
			}
		})
		summary := chat.Summary
		if summary == "" {
			summary = chat.Username
		}
		ui.Text(r.C, summary).FontSize(11).Muted().Ellipsis()
	})
}

func (m *appModel) centerPane(c ui.C) {
	if !m.connected && !m.booting {
		m.onboarding(c)
		return
	}
	if m.searchActive {
		m.searchPane(c)
		return
	}
	if !m.status.KeysReady && m.selectedChat == "" {
		m.keysHelp(c)
		return
	}
	if m.selectedChat == "" {
		ui.Column(c).Grow(1).FillHeight().Items(ui.Center).Justify(ui.Center).Gap(8).Children(func() {
			ui.Text(c, "选择一个会话查看消息").FontSize(14).Muted()
			ui.Text(c, "只读浏览：不会向微信写入任何数据").FontSize(11).Muted()
		})
		return
	}
	m.timelinePane(c)
}

func (m *appModel) keysHelp(c ui.C) {
	theme := c.Theme()
	ui.Column(c).Grow(1).FillHeight().Pad(28).Gap(12).Items(ui.Center).Justify(ui.Center).Children(func() {
		ui.Text(c, "数据库密钥未就绪").FontSize(18).Bold().Color(theme.Danger)
		ui.Paragraph(c, "没有有效的数据库密钥时无法解密聊天记录。可以尝试自动提取：该操作会退出并重新打开微信以捕获密钥，请先保存其他工作。", 4).FontSize(12).Muted().MaxWidth(560).TextCenter()
		if m.status.KeysTotal > 0 {
			ui.Text(c, fmt.Sprintf("有效密钥 %d / %d", m.status.KeysValid, m.status.KeysTotal)).FontSize(11).Muted().Mono()
		}
		if m.status.Error != "" {
			ui.Paragraph(c, m.status.Error, 3).FontSize(11).Color(theme.Danger).MaxWidth(560).TextCenter()
		}
		ui.Row(c).Gap(10).Children(func() {
			if ui.Button(c, "刷新状态").Outline().Clicked() {
				m.refreshStatus()
			}
			if ui.Button(c, "提取密钥…").Clicked() {
				m.keysModal = true
			}
			if ui.Button(c, "打开设置").Ghost().Clicked() {
				m.tab = railSettings
			}
		})
	})
}

func (m *appModel) timelinePane(c ui.C) {
	theme := c.Theme()
	tl := m.timelines.Get(m.selectedChat)
	rows := tl.Rows
	chatName := m.selectedChat
	for _, chat := range m.chats {
		if chat.Username == m.selectedChat {
			chatName = chat.DisplayName()
			break
		}
	}

	ui.Column(c).Grow(1).MinWidth(0).Shrink(1).Background(theme.Background).Children(func() {
		ui.Row(c).FillWidth().PadX(14).PadY(9).Gap(10).Items(ui.Center).Background(theme.Card).Children(func() {
			ui.Text(c, chatName).FontSize(14).Bold().Ellipsis()
			ui.Text(c, m.selectedChat).FontSize(11).Muted().Mono().Ellipsis()
			ui.Spacer(c)
			if tl.Loading {
				ui.Spinner(c)
			}
			ui.Text(c, fmt.Sprintf("已加载 %d 条", len(rows))).FontSize(11).Muted().Mono()
		})
		ui.Divider(c)

		// "Load older" stays reachable at the top of the timeline.
		if len(rows) == 0 && tl.Loaded && !tl.Loading {
			ui.Text(c, "这个会话没有可显示的消息").FontSize(12).Muted().Pad(16)
		}
		if tl.Err != "" {
			ui.Text(c, "加载失败："+tl.Err).FontSize(12).Color(theme.Danger).PadX(14).PadY(6)
		}
		if tl.HasMore && len(rows) > 0 {
			ui.Row(c).FillWidth().PadX(14).PadY(6).Items(ui.Center).Gap(8).Children(func() {
				if m.loadingOlder {
					ui.Spinner(c)
					ui.Text(c, "正在加载更早消息…").FontSize(11).Muted()
				} else {
					if ui.Button(c, "加载更早").Outline().Small().Clicked() {
						m.loadOlder()
					}
					ui.Text(c, "向上滚动到顶部也会加载").FontSize(11).Muted()
				}
			})
		}
		if len(rows) == 0 {
			if tl.Loading {
				ui.Text(c, "正在加载消息…").FontSize(12).Muted().Pad(16)
			}
			return
		}

		if m.pendingScrollEnd {
			m.timelineList.ScrollToEnd()
			m.pendingScrollEnd = false
		}
		ui.List(c, &m.timelineList, len(rows), m.messageRow).Label("消息时间线").Grow(1)
		// 历史分页按需触发（“加载更早”按钮）；不在首屏渲染后自动连锁加载，
		// 避免一打开会话就连续拉取 2000 条（首屏只取 50 条，性能更好）。
	})
}

func (m *appModel) messageRow(r ui.ListRow) {
	theme := r.C.Theme()
	tl := m.timelines.Peek(m.selectedChat)
	if tl == nil || r.Index < 0 || r.Index >= len(tl.Rows) {
		return
	}
	msg := tl.Rows[r.Index]
	r.Element.PadY(8).PadX(14).Gap(8).Hover(ui.Look{}.Background(theme.Hover))

	ui.Column(r.C).Grow(1).MinWidth(0).Shrink(1).Gap(3).Children(func() {
		ui.Row(r.C).FillWidth().Gap(8).Items(ui.Center).Children(func() {
			sender := msg.SenderName
			if sender == "" {
				sender = msg.Sender
			}
			if sender == "" {
				sender = "未知发送者"
			}
			if msg.IsSelf {
				sender = "我"
			}
			ui.Text(r.C, sender).FontSize(12).Bold().Ellipsis().MaxWidth(180)
			ui.Badge(r.C, kindLabel(msg.Kind))
			if msg.Time > 0 {
				ui.Text(r.C, formatTimestamp(msg.Time)).FontSize(10).Muted().Mono()
			}
			if msg.Shard != "" {
				ui.Text(r.C, "分片 "+msg.Shard).FontSize(10).Muted().Mono()
			}
			ui.Spacer(r.C)

			if kind := msg.MediaKind(); kind != "" {
				key := m.mediaKey(msg)
				st := m.mediaState[key]
				if st != nil && st.Busy {
					ui.Text(r.C, "取回中…").FontSize(11).Muted()
				} else if ui.Button(r.C, "保存"+kindLabel(kind)).Outline().Small().Clicked() {
					m.fetchMedia(msg)
				}
				if st != nil && st.Path != "" {
					if ui.Button(r.C, "打开").Small().Ghost().Clicked() {
						m.openPath(st.Path)
					}
				}
			}
		})

		content := msg.Display
		if content == "" {
			content = msg.Content
		}
		if content == "" {
			content = "[" + kindLabel(msg.Kind) + "]"
		}
		ui.Paragraph(r.C, content, 8).FontSize(13).OverflowWrap(ui.OverflowWrapAnywhere)

		if kind := msg.MediaKind(); kind != "" {
			if st := m.mediaState[m.mediaKey(msg)]; st != nil {
				switch {
				case st.Err != "":
					ui.Text(r.C, "取回失败："+st.Err).FontSize(11).Color(theme.Danger)
				case st.Path != "":
					ui.Text(r.C, "已保存："+st.Path).FontSize(11).Color(theme.Success).Ellipsis()
				}
			}
		}
	})
}

func (m *appModel) inspector(c ui.C) {
	theme := c.Theme()
	tl := m.timelines.Peek(m.selectedChat)
	loaded := 0
	hasMore := false
	if tl != nil {
		loaded = len(tl.Rows)
		hasMore = tl.HasMore
	}
	chatName := m.selectedChat
	isGroup := strings.HasSuffix(m.selectedChat, "@chatroom")
	for _, chat := range m.chats {
		if chat.Username == m.selectedChat {
			chatName = chat.DisplayName()
			isGroup = chat.IsGroup()
			break
		}
	}

	ui.Scroll(c).Grow(1).Children(func() {
		ui.Column(c).FillWidth().Pad(14).Gap(10).Children(func() {
			ui.Text(c, "会话详情").FontSize(13).Bold()
			ui.Text(c, chatName).FontSize(15).Bold()
			ui.Text(c, m.selectedChat).FontSize(11).Muted().Mono().Ellipsis()
			ui.Row(c).Gap(6).Items(ui.Center).Children(func() {
				if isGroup {
					ui.Badge(c, "群聊")
				} else {
					ui.Badge(c, "单聊")
				}
			})
			ui.Divider(c)

			m.infoRow(c, "消息计数", fmt.Sprintf("已加载 %d 条", loaded))
			if hasMore {
				m.infoRow(c, "", "还有更早的消息")
			}
			ui.Divider(c)

			if ui.Button(c, "导出聊天记录").Outline().FillWidth().Clicked() {
				m.startExport()
			}
			if ui.Button(c, "刷新消息").Ghost().FillWidth().Clicked() {
				m.reloadChat()
			}
			if m.exportRunning {
				ui.Row(c).Gap(6).Items(ui.Center).Children(func() {
					ui.Spinner(c)
					ui.Text(c, "正在导出…").FontSize(11).Muted()
				})
			}
			if m.exportStatus != "" {
				ui.Paragraph(c, m.exportStatus, 4).FontSize(11).Color(theme.MutedForeground)
			}
			ui.Divider(c)
			ui.Text(c, "只读模式").FontSize(12).Bold()
			ui.Paragraph(c, "本应用只读取本地微信数据与缓存，不会发送消息、不会修改聊天记录，也不会写入微信数据目录。", 5).FontSize(11).Muted()
		})
	})
}

func (m *appModel) infoRow(c ui.C, label, value string) {
	ui.Row(c).FillWidth().Gap(8).Items(ui.Center).Children(func() {
		if label != "" {
			ui.Text(c, label).FontSize(11).Muted()
		}
		ui.Spacer(c)
		ui.Text(c, value).FontSize(11).Ellipsis().MaxWidth(220)
	})
}

func (m *appModel) searchPane(c ui.C) {
	theme := c.Theme()
	ui.Column(c).Grow(1).MinWidth(0).Shrink(1).Background(theme.Background).Children(func() {
		ui.Row(c).FillWidth().PadX(14).PadY(9).Gap(10).Items(ui.Center).Background(theme.Card).Children(func() {
			ui.Text(c, "搜索结果").FontSize(14).Bold()
			ui.Text(c, "“"+m.searchText+"”").FontSize(12).Muted()
			if m.searchLoading {
				ui.Spinner(c)
			}
			ui.Spacer(c)
			ui.Text(c, fmt.Sprintf("消息 %d · 联系人 %d", len(m.searchHits), len(m.contactHits))).FontSize(11).Muted().Mono()
		})
		ui.Divider(c)

		if m.searchErr != "" {
			ui.Text(c, "搜索出错："+m.searchErr).FontSize(12).Color(theme.Danger).Pad(12)
		}
		if m.searchIndexStatus != "" {
			ui.Text(c, m.searchIndexStatus).FontSize(11).Muted().PadX(14).PadY(6)
		}
		if !m.status.SearchReady {
			ui.Row(c).FillWidth().PadX(14).PadY(4).Gap(8).Items(ui.Center).Children(func() {
				if m.status.SearchBuilding {
					ui.Spinner(c)
					ui.Text(c, "正在建立搜索索引（后台运行，不影响聊天浏览）…").FontSize(11).Muted()
				} else if ui.Button(c, "建立搜索索引").Outline().Small().Clicked() {
					m.rebuildSearch()
				}
			})
		}

		if len(m.contactHits) == 0 && len(m.searchHits) == 0 && !m.searchLoading {
			ui.Text(c, "没有找到匹配的联系人或消息。").FontSize(12).Muted().Pad(16)
			return
		}

		ui.Scroll(c).Grow(1).Children(func() {
			ui.Column(c).FillWidth().PadX(14).PadY(10).Gap(10).Children(func() {
				if len(m.contactHits) > 0 {
					ui.Text(c, "联系人").FontSize(12).Bold().Muted()
					for i := range m.contactHits {
						contact := m.contactHits[i]
						ui.Row(c).FillWidth().Pad(8).Gap(8).Items(ui.Center).Radius(8).Background(theme.Card).Children(func() {
							ui.Column(c).Grow(1).Gap(2).Children(func() {
								ui.Text(c, contact.DisplayName()).FontSize(13).Bold().Ellipsis()
								ui.Text(c, contact.Username).FontSize(11).Muted().Mono().Ellipsis()
							})
							if ui.Button(c, "打开会话").Outline().Small().Clicked() {
								m.openChatFromSearch(contact.Username)
							}
						})
					}
				}
				if len(m.searchHits) > 0 {
					ui.Text(c, "消息").FontSize(12).Bold().Muted()
					for i := range m.searchHits {
						hit := m.searchHits[i]
						ui.Row(c).FillWidth().Pad(8).Gap(8).Items(ui.Center).Radius(8).Background(theme.Card).Children(func() {
							ui.Column(c).Grow(1).Gap(2).Children(func() {
								title := hit.ChatName
								if title == "" {
									title = hit.Chat
								}
								ui.Row(c).Gap(6).Items(ui.Center).Children(func() {
									ui.Text(c, title).FontSize(13).Bold().Ellipsis().MaxWidth(240)
									if hit.CreateTime > 0 {
										ui.Text(c, formatTimestamp(hit.CreateTime)).FontSize(10).Muted().Mono()
									}
									if hit.Type != "" {
										ui.Badge(c, hit.Type)
									}
								})
								ui.Text(c, hit.Snippet).FontSize(12).Muted().Ellipsis()
							})
							if ui.Button(c, "查看").Outline().Small().Clicked() {
								m.openChatFromSearch(hit.Chat)
							}
						})
					}
				}
			})
		})
	})
}

func (m *appModel) momentsPane(c ui.C) {
	theme := c.Theme()
	ui.Column(c).Grow(1).FillHeight().Background(theme.Background).Children(func() {
		ui.Row(c).FillWidth().PadX(16).PadY(10).Gap(10).Items(ui.Center).Background(theme.Card).Children(func() {
			ui.Text(c, "朋友圈").FontSize(15).Bold()
			ui.Text(c, fmt.Sprintf("已加载 %d 条", len(m.moments))).FontSize(11).Muted().Mono()
			if m.momentsLoading {
				ui.Spinner(c)
			}
			ui.Spacer(c)
			if ui.Button(c, "刷新").Outline().Small().Clicked() {
				m.loadMoments(true)
			}
		})
		ui.Divider(c)
		if m.momentsErr != "" {
			ui.Text(c, "加载失败："+m.momentsErr).FontSize(12).Color(theme.Danger).Pad(12)
		}
		if len(m.moments) == 0 {
			msg := "暂无朋友圈动态"
			if m.momentsLoading {
				msg = "正在加载朋友圈…"
			}
			ui.Text(c, msg).FontSize(12).Muted().Pad(16)
			return
		}
		ui.List(c, &m.momentsList, len(m.moments), m.momentRow).Label("朋友圈列表").Grow(1)
		ui.Divider(c)
		ui.Row(c).FillWidth().PadX(16).PadY(9).Gap(10).Items(ui.Center).Background(theme.Card).Children(func() {
			if m.momentsHasMore {
				if ui.Button(c, "加载更多").Outline().Small().Clicked() {
					m.loadMoreMoments()
				}
			} else {
				ui.Text(c, "没有更多了").FontSize(11).Muted()
			}
			ui.Spacer(c)
			if m.momentsLoading {
				ui.Text(c, "正在加载…").FontSize(11).Muted()
			}
		})
	})
}

func (m *appModel) momentRow(r ui.ListRow) {
	theme := r.C.Theme()
	if r.Index < 0 || r.Index >= len(m.moments) {
		return
	}
	moment := m.moments[r.Index]
	r.Element.PadY(8).PadX(16).Hover(ui.Look{}.Background(theme.Hover))
	ui.Column(r.C).Grow(1).Gap(5).Pad(10).Radius(10).Background(theme.Card).Children(func() {
		ui.Row(r.C).FillWidth().Gap(8).Items(ui.Center).Children(func() {
			ui.Text(r.C, moment.Nickname).FontSize(13).Bold().Ellipsis().MaxWidth(240)
			if moment.CreateTime > 0 {
				ui.Text(r.C, formatTimestamp(moment.CreateTime)).FontSize(10).Muted().Mono()
			}
			if moment.Location != "" {
				ui.Text(r.C, moment.Location).FontSize(10).Muted().Ellipsis().MaxWidth(140)
			}
			ui.Spacer(r.C)
			if moment.ImageCount > 0 {
				ui.Badge(r.C, fmt.Sprintf("图片 %d", moment.ImageCount))
			}
			if moment.VideoCount > 0 {
				ui.Badge(r.C, fmt.Sprintf("视频 %d", moment.VideoCount))
			}
		})
		if moment.Text != "" {
			ui.Paragraph(r.C, moment.Text, 10).FontSize(13).OverflowWrap(ui.OverflowWrapAnywhere)
		}
		if moment.LikeCount > 0 || moment.CommentCount > 0 {
			parts := make([]string, 0, 2)
			if moment.LikeCount > 0 {
				parts = append(parts, fmt.Sprintf("赞 %d", moment.LikeCount))
			}
			if moment.CommentCount > 0 {
				parts = append(parts, fmt.Sprintf("评论 %d", moment.CommentCount))
			}
			ui.Text(r.C, strings.Join(parts, " · ")).FontSize(11).Muted()
		}
		if len(moment.Likes) > 0 {
			ui.Text(r.C, "赞："+truncate(strings.Join(moment.Likes, "、"), 120)).FontSize(11).Muted().Ellipsis()
		}
		if len(moment.Comments) > 0 {
			ui.Text(r.C, truncate(strings.Join(moment.Comments, "  |  "), 160)).FontSize(11).Muted().Ellipsis()
		}
	})
}

func (m *appModel) settingsPane(c ui.C) {
	theme := c.Theme()
	ui.Column(c).Grow(1).FillHeight().Background(theme.Background).Children(func() {
		ui.Row(c).FillWidth().PadX(16).PadY(10).Gap(10).Items(ui.Center).Background(theme.Card).Children(func() {
			ui.Text(c, "设置与状态").FontSize(15).Bold()
			if m.booting {
				ui.Spinner(c)
			}
			ui.Spacer(c)
			if ui.Button(c, "刷新状态").Outline().Small().Clicked() {
				m.refreshStatus()
			}
		})
		ui.Divider(c)
		ui.Scroll(c).Grow(1).Children(func() {
			ui.Column(c).FillWidth().Pad(18).Gap(14).MaxWidth(820).Children(func() {
				// --- status card ---
				ui.Column(c).FillWidth().Pad(14).Gap(8).Radius(10).Background(theme.Card).Border(1, theme.Border).Children(func() {
					ui.Text(c, "运行状态").FontSize(13).Bold()
					m.infoRow(c, "账号", fallback(m.status.Account, "（未识别）"))
					m.infoRow(c, "昵称 / wxid", fallback(strings.TrimSpace(m.status.NickName+" "+m.status.Wxid), "—"))
					m.infoRow(c, "数据目录", fallback(m.status.DBDir, "—"))
					m.infoRow(c, "缓存目录", fallback(m.status.CacheDir, "—"))
					keysState := "缺失"
					if m.status.KeysReady {
						keysState = fmt.Sprintf("就绪（%d/%d）", m.status.KeysValid, m.status.KeysTotal)
					}
					m.infoRow(c, "数据库密钥", keysState)
					imgState := "缺失"
					if m.status.ImageKey {
						imgState = "就绪"
					}
					m.infoRow(c, "图片密钥", imgState)
					m.infoRow(c, "silkdec 路径", fallback(m.silkdecInput, "（未配置，语音转码不可用）"))
					if len(m.status.KeysMissing) > 0 {
						ui.Paragraph(c, "缺失密钥文件："+strings.Join(m.status.KeysMissing, ", "), 3).FontSize(11).Color(theme.Danger)
					}
					if m.status.Error != "" {
						ui.Paragraph(c, "错误："+m.status.Error, 3).FontSize(11).Color(theme.Danger)
					}
					if m.sidecarErr != "" {
						ui.Paragraph(c, "Sidecar："+m.sidecarErr, 3).FontSize(11).Color(theme.Danger)
					}
					if m.settingsErr != "" {
						ui.Paragraph(c, m.settingsErr, 3).FontSize(11).Color(theme.Danger)
					}
					if m.keyProgress != "" {
						ui.Paragraph(c, "密钥提取："+m.keyProgress, 3).FontSize(11).Muted()
					}
					if len(m.accounts) > 1 {
						names := make([]string, 0, len(m.accounts))
						for _, a := range m.accounts {
							label := a.Account
							if a.Wxid != "" && a.Wxid != a.Account {
								label += " (" + a.Wxid + ")"
							}
							if a.Active {
								label += " · 当前"
							}
							names = append(names, label)
						}
						ui.Paragraph(c, "检测到的账号："+truncate(strings.Join(names, "，"), 200), 3).FontSize(11).Muted()
					}
					ui.Row(c).Gap(8).Children(func() {
						if ui.Button(c, "提取密钥…").Outline().Small().Clicked() {
							m.keysModal = true
						}
						if ui.Button(c, "刷新").Ghost().Small().Clicked() {
							m.refreshStatus()
						}
					})
				})

				// --- appearance & silkdec ---
				ui.Column(c).FillWidth().Pad(14).Gap(10).Radius(10).Background(theme.Card).Border(1, theme.Border).Children(func() {
					ui.Text(c, "外观").FontSize(13).Bold()
					ui.Text(c, "主题").FontSize(12).Muted()
					ui.Choice(c, &m.themeChoice, []string{"system", "light", "dark"}, func(s string) string {
						switch s {
						case "light":
							return "浅色"
						case "dark":
							return "深色"
						}
						return "跟随系统"
					})
					if m.themeChoice != m.appliedTheme {
						m.applyTheme(m.themeChoice)
					}
					ui.Divider(c)
					ui.Text(c, "silkdec 路径（语音转码工具，可选）").FontSize(12).Muted()
					ui.Row(c).FillWidth().Gap(8).Items(ui.Center).Children(func() {
						ui.TextField(c, &m.silkdecInput, "silkdec 路径", "/path/to/silkdec").Grow(1)
						if ui.Button(c, "保存").Outline().Small().Clicked() {
							m.saveSetting("silkdec_path", strings.TrimSpace(m.silkdecInput))
						}
					})
				})

				// --- read-only explanation ---
				ui.Column(c).FillWidth().Pad(14).Gap(8).Radius(10).Background(theme.Card).Border(1, theme.Border).Children(func() {
					ui.Text(c, "只读说明").FontSize(13).Bold()
					ui.Paragraph(c, "wechatauto 仅以只读方式解密并查询本地微信数据库副本与媒体缓存：不发送消息、不修改会话、不写入微信数据目录。导出与媒体保存只会写入你指定的输出目录。", 6).FontSize(12).Muted()
				})

				// --- search index ---
				ui.Column(c).FillWidth().Pad(14).Gap(8).Radius(10).Background(theme.Card).Border(1, theme.Border).Children(func() {
					ui.Text(c, "搜索索引").FontSize(13).Bold()
					avail := "不可用"
					if m.status.SearchAvailable {
						avail = "可用"
					}
					m.infoRow(c, "状态", avail)
					ready := "未就绪"
					if m.status.SearchReady {
						ready = "就绪"
					}
					m.infoRow(c, "索引", ready)
					m.infoRow(c, "已索引消息", fmt.Sprintf("%d", m.status.SearchIndexed))
					if m.status.SearchLastBuild != "" {
						m.infoRow(c, "上次构建", m.status.SearchLastBuild)
					}
					if m.status.SearchReason != "" {
						ui.Paragraph(c, "说明："+m.status.SearchReason, 3).FontSize(11).Muted()
					}
					if m.status.SearchBuilding {
						ui.Row(c).Gap(6).Items(ui.Center).Children(func() {
							ui.Spinner(c)
							ui.Text(c, "正在重建索引…").FontSize(11).Muted()
						})
					}
					if ui.Button(c, "重建搜索索引").Outline().Small().Clicked() {
						m.rebuildSearch()
					}
				})

				// --- listener placeholder ---
				ui.Column(c).FillWidth().Pad(14).Gap(8).Radius(10).Background(theme.Card).Border(1, theme.Border).Children(func() {
					ui.Text(c, "监听（预留）").FontSize(13).Bold()
					state := "未运行"
					if m.status.ListenerRunning {
						state = "运行中"
					}
					m.infoRow(c, "状态", state)
					ui.Paragraph(c, "实时监听界面将在后续版本开放，此处预留位置并展示 sidecar 状态。", 3).FontSize(11).Muted()
				})
			})
		})
	})
}

func (m *appModel) onboarding(c ui.C) {
	theme := c.Theme()
	ui.Column(c).Grow(1).FillHeight().Pad(28).Gap(12).Items(ui.Center).Justify(ui.Center).Children(func() {
		ui.Text(c, "无法连接微信数据服务").FontSize(18).Bold()
		ui.Text(c, "UI 通过 Python sidecar（python -m wechatauto serve）读取本地只读数据。").FontSize(12).Muted()
		if m.booting {
			ui.Row(c).Gap(8).Items(ui.Center).Children(func() {
				ui.Spinner(c)
				ui.Text(c, "正在启动 sidecar 并读取状态…").FontSize(12).Muted()
			})
			return
		}
		if m.sidecarErr != "" {
			ui.Column(c).MaxWidth(640).Pad(12).Gap(6).Radius(8).Background(theme.Card).Border(1, theme.Border).Children(func() {
				ui.Text(c, "错误信息").FontSize(12).Bold().Color(theme.Danger)
				ui.Paragraph(c, m.sidecarErr, 6).FontSize(12).OverflowWrap(ui.OverflowWrapAnywhere)
				if tail := m.client.StderrTail(8); len(tail) > 0 {
					ui.Text(c, "Sidecar stderr（末尾）").FontSize(11).Muted()
					for _, line := range tail {
						ui.Text(c, truncate(line, 180)).FontSize(10).Muted().Mono()
					}
				}
			})
		}
		if m.connected && !m.status.KeysReady {
			ui.Column(c).MaxWidth(640).Pad(12).Gap(6).Radius(8).Background(theme.Card).Border(1, theme.Border).Children(func() {
				ui.Text(c, "数据库密钥未就绪").FontSize(13).Bold().Color(theme.Danger)
				ui.Paragraph(c, "没有有效的数据库密钥时无法解密聊天记录。可以尝试自动提取：该操作会退出并重新打开微信以捕获密钥，请先保存其他工作。", 5).FontSize(12).Muted()
				if m.status.KeysTotal > 0 {
					ui.Text(c, fmt.Sprintf("有效密钥 %d / %d", m.status.KeysValid, m.status.KeysTotal)).FontSize(11).Muted().Mono()
				}
			})
		}
		ui.Row(c).Gap(10).Children(func() {
			if ui.Button(c, "重试连接").Outline().Clicked() {
				m.refreshAll()
			}
			if ui.Button(c, "提取密钥…").Clicked() {
				m.keysModal = true
			}
			if ui.Button(c, "查看设置与帮助").Ghost().Clicked() {
				m.tab = railSettings
			}
		})
		ui.Text(c, "提示：确保 Python sidecar 可用（WECHATAUTO_PYTHON 或 ../.venv/bin/python），并在仓库根目录运行。").FontSize(11).Muted()
	})
}

func (m *appModel) keysModalView(c ui.C) {
	theme := c.Theme()
	ui.Modal(c, &m.keysModal, "提取数据库密钥", ui.ModalSpec{
		Description: "提取密钥会退出并重新打开微信，期间窗口会短暂中断。",
		Width:       480,
	}, func() {
		ui.Column(c).FillWidth().Gap(10).Children(func() {
			ui.Text(c, "此操作将：").FontSize(12).Bold()
			ui.Text(c, "1. 退出当前微信进程；").FontSize(12)
			ui.Text(c, "2. 重新启动微信并捕获数据库密钥；").FontSize(12)
			ui.Text(c, "3. 将密钥保存到本地缓存（仅用于只读解密）。").FontSize(12)
			ui.Paragraph(c, "请先保存其他正在编辑的内容。提取过程可能弹出系统权限提示，进度会显示在下方。", 4).FontSize(12).Muted()
			if m.extracting {
				ui.Row(c).Gap(8).Items(ui.Center).Children(func() {
					ui.Spinner(c)
					ui.Text(c, "正在提取密钥…").FontSize(12).Color(theme.Primary)
				})
			}
			if m.keyProgress != "" {
				ui.Text(c, truncate(m.keyProgress, 140)).FontSize(11).Muted().Mono().Ellipsis()
			}
			if len(m.keyLog) > 0 {
				for _, line := range m.keyLog {
					ui.Text(c, truncate(line, 120)).FontSize(10).Muted().Mono().Ellipsis()
				}
			}
		})
	}, func() {
		if m.extracting {
			ui.Button(c, "提取中…").Outline().Disabled(true)
		} else {
			if ui.Button(c, "取消").Outline().Clicked() {
				m.keysModal = false
			}
			if ui.Button(c, "退出微信并提取").Destructive().Clicked() {
				m.keysModal = false
				m.confirmExtract()
			}
		}
	})
}

func fallback(s, def string) string {
	if strings.TrimSpace(s) == "" {
		return def
	}
	return s
}

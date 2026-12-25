/**
 * 对话小报桌面端统一视觉 Token 与组件样式常量（「素笺·墨韵」Editorial Paper & Ink）。
 * 与长图海报 `wechatcli/digest_poster.py` 共用同一套色板与语义层级，确保桌面界面与成品长图视觉同源。
 */

export const colors = {
  // 表面与层级
  bgCanvas: "#F4F2EE",
  bgSidebar: "#FAF9F6",
  bgSurface: "#FFFFFF",
  bgPaper: "#FCFBF8",
  bgSubtle: "#EFECE6",
  bgHover: "#EAE6DE",

  // 文字（均满足 WCAG AA/AAA）
  ink: "#181B22",
  body: "#363B47",
  muted: "#5E6575",
  subtle: "#788090",

  // 品牌与强调（群青墨蓝 + 赭陶点睛）
  accent: "#284B7A",
  accentHover: "#1E3B63",
  accentActive: "#162C4B",
  accentSoft: "#EBF1F8",
  accentSoftHover: "#DDE8F4",
  accentBorder: "#C6D6E8",
  warm: "#C47B50",
  warmText: "#9A502C",
  warmSoft: "#F7EFE9",
  warmBorder: "#E8D5C7",

  // 边框与遮罩
  border: "#E3DFD7",
  borderSubtle: "#ECE9E2",
  backdrop: "rgba(24, 27, 34, 0.42)",
  white: "#FFFFFF",

  // 语义三态
  ok: "#1F6F50",
  okBg: "#ECF7F2",
  okBorder: "#BBE3D2",
  danger: "#B42B2B",
  dangerBg: "#FDF2F2",
  dangerBorder: "#F5C6C6",
  info: "#284B7A",
  infoBg: "#EEF3F9",
  infoBorder: "#C8D7E9",
} as const;

export const radius = {
  badge: 6,
  control: 8,
  row: 10,
  card: 12,
  modal: 16,
  pill: 999,
} as const;

export const shadows = {
  segmented: "0 1px 2px rgba(24, 27, 34, 0.08)",
  card: "0 1px 2px rgba(24, 27, 34, 0.05), 0 4px 12px rgba(24, 27, 34, 0.04)",
  cta: "0 2px 6px rgba(40, 75, 122, 0.22), 0 1px 2px rgba(24, 27, 34, 0.08)",
  poster: "0 2px 6px rgba(24, 27, 34, 0.06), 0 14px 36px rgba(24, 27, 34, 0.10)",
  toast: "0 8px 24px rgba(24, 27, 34, 0.12)",
  modal: "0 24px 60px rgba(24, 27, 34, 0.22)",
  popup: "0 10px 28px rgba(24, 27, 34, 0.14)",
} as const;

export const layout = {
  topBarHeight: 56,
  sidebarWidth: 308,
  settingsCardMax: 540,
  settingsWideCardMax: 680,
  emptyMax: 460,
  modalMax: 448,
  posterStageMax: 680,
  wideBreakpoint: 1220,
} as const;

export const tabularNums = { fontVariant: ["tabular-nums"] as ("tabular-nums")[] };
export const continuousCurve = { borderCurve: "continuous" as const };

// 统一交互状态、焦点环与禁用透明度，所有固定高度按钮均显式包含 items-center justify-center。
export const focusRing = "focus-visible:ring-2 focus-visible:ring-[#284B7A]/30";
export const disabledState = "disabled:opacity-45";

export const ui = {
  focusRing,
  disabledState,
  primaryButton: `flex-row items-center justify-center gap-2 rounded-[10px] bg-[#284B7A] hover:bg-[#1E3B63] active:bg-[#162C4B] ${disabledState} ${focusRing}`,
  softAccentButton: `flex-row items-center justify-center gap-1.5 rounded-[8px] border border-[#C6D6E8] bg-[#EBF1F8] hover:bg-[#DDE8F4] active:bg-[#D2E0F0] ${disabledState} ${focusRing}`,
  outlineButton: `flex-row items-center justify-center gap-1.5 rounded-[8px] border border-[#E3DFD7] bg-[#FFFFFF] hover:bg-[#FAF9F6] active:bg-[#EFECE6] ${disabledState} ${focusRing}`,
  ghostButton: `flex-row items-center justify-center gap-1.5 rounded-[8px] hover:bg-[#EAE6DE] active:bg-[#E3DFD7] ${disabledState} ${focusRing}`,
  subtleButton: `flex-row items-center justify-center gap-1.5 rounded-[8px] bg-[#EFECE6] hover:bg-[#EAE6DE] active:bg-[#E3DFD7] ${disabledState} ${focusRing}`,
  dangerOutlineButton: `flex-row items-center justify-center gap-1.5 rounded-[8px] border border-[#F5C6C6] bg-[#FFFFFF] hover:bg-[#FDF2F2] active:bg-[#FAE5E5] ${disabledState} focus-visible:ring-2 focus-visible:ring-[#B42B2B]/30`,
  iconButton: `items-center justify-center rounded-[8px] hover:bg-[#EAE6DE] active:bg-[#E3DFD7] ${disabledState} ${focusRing}`,
  inputField: `h-10 rounded-[8px] border border-[#E3DFD7] bg-[#FFFFFF] px-3 text-[14px] text-[#181B22] focus:border-[#284B7A] ${focusRing}`,
  linkButton: `flex-row items-center justify-center gap-1 rounded-[6px] px-1.5 py-1 hover:bg-[#EAE6DE] active:bg-[#E3DFD7] ${disabledState} ${focusRing}`,
} as const;

export type NoticeTone = "info" | "ok" | "error";

export function toastPalette(tone: NoticeTone, busy: boolean) {
  if (busy) {
    return { bg: colors.infoBg, border: colors.infoBorder, ink: colors.info };
  }
  if (tone === "error") {
    return { bg: colors.dangerBg, border: colors.dangerBorder, ink: colors.danger };
  }
  if (tone === "ok") {
    return { bg: colors.okBg, border: colors.okBorder, ink: colors.ok };
  }
  return { bg: colors.infoBg, border: colors.infoBorder, ink: colors.info };
}

export function modeBadgePalette(mode: "live" | "demo" | "index") {
  if (mode === "live") {
    return { bg: colors.okBg, border: colors.okBorder, ink: colors.ok, dot: colors.ok };
  }
  if (mode === "demo") {
    return { bg: colors.warmSoft, border: colors.warmBorder, ink: colors.warmText, dot: colors.warm };
  }
  return { bg: colors.accentSoft, border: colors.accentBorder, ink: colors.accent, dot: colors.accent };
}

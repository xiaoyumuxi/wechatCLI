import process from "process";

// 连接由启动程序直接传给助手；LIVE 表示独立实时模式（上游自行打开微信读取器）。
export const linked = !!(process.env.WECHATCLI_DIGEST_LINK || process.env.WECHATCLI_DIGEST_LIVE);

const api = (process.env.WECHATCLI_DIGEST_API || "").trim();

const unavailable = linked ? "无法启动小报服务，请确认上游服务可用后重新打开小报。" :
  "无法启动小报服务。请激活项目的 Python 虚拟环境，再运行 nsh run desktop。";

// 只展示上游的简短中文提示，不把底层异常、请求地址或凭据当作提示回显。
function serviceError(error: unknown) {
  if (typeof error === "string" && error.length <= 160 && /[\u4e00-\u9fff]/.test(error) &&
      /^(?:[\u4e00-\u9fff ，。！？、：；（）「」·,.!?:;()]|AI|API|HTTP|[0-9]{1,3}(?![0-9]))+$/.test(error)) return error;
  if (typeof error === "string") {
    if (/断开|连接失效|未连接|授权失效|未登录|离线/.test(error)) return "连接不可用，请检查登录状态后重新打开小报。";
    if (/超时|timeout/i.test(error)) return "请求超时，请检查连接后重试。";
    if (/密钥|鉴权|认证|401|403/.test(error)) return "服务认证失败，请检查总结设置。";
    if (/限流|429/.test(error)) return "服务请求过于频繁，请稍后重试。";
  }
  return "小报服务请求失败，请检查连接和总结设置。";
}

function parseReply<T>(out: string): T {
  let data: { ok?: boolean; error?: unknown };
  try { data = JSON.parse(out); }
  catch { throw new Error("小报服务响应异常，请检查项目版本。"); }
  if (data && data.ok === true) return data as T;
  throw new Error(serviceError(data?.error));
}

// 上游只允许本机回环地址，避免把模型密钥发到远端服务。
function endpoint(): string | null {
  if (!api) return null;
  try {
    const url = new URL(api);
    if ((url.protocol === "http:" || url.protocol === "https:")
        && (url.hostname === "127.0.0.1" || url.hostname === "localhost" || url.hostname === "[::1]")) {
      return url.toString();
    }
  } catch { /* 落到下方统一提示 */ }
  return "";
}

function requestHttp<T>(url: string, body: object, timeoutMs: number): Promise<T> {
  return new Promise((resolve, reject) => {
    let done = false;
    const signal = AbortSignal.timeout(timeoutMs);
    fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
      signal,
    }).then(async response => {
      if (response.status === 413) { reject(new RequestTooLarge()); return; }
      const text = await response.text();
      if (done) return;
      done = true;
      try { resolve(parseReply<T>(text)); }
      catch (error) { reject(error); }
    }).catch((error: unknown) => {
      if (done) return;
      done = true;
      const name = error && typeof error === "object" && "name" in error && typeof error.name === "string"
        ? error.name : "";
      reject(new Error(name === "TimeoutError" || name === "AbortError"
        ? "本次操作超时，请重新检查进度。"
        : "小报上游 API 连接失败，请确认服务地址和状态后重试。"));
    });
  });
}

export class RequestTooLarge extends Error {
  constructor() { super("请求过大，请减少截图或压缩后重新选择。"); }
}

// NSH 最多排队 1 MiB。只重试未入队的块，绝不重发整个请求。
export async function writeRequest(child: { write(text: string): void; end(): void }, text: string) {
  const deadline = Date.now() + 30000;
  for (let start = 0; start < text.length;) {
    let stop = Math.min(start + 128 * 1024, text.length);
    if (stop < text.length && /[\uD800-\uDBFF]/.test(text[stop - 1])) stop--;
    try { child.write(text.slice(start, stop)); }
    catch (e) {
      if (!e || typeof e !== "object" || !("code" in e) || e.code !== "ERR_NSH_QUOTA_EXCEEDED" || Date.now() >= deadline) throw e;
      await new Promise(resolve => setTimeout(resolve, 20));
      continue;
    }
    start = stop;
  }
  child.end();
}

// 默认走固定的本地助手；配置 WECHATCLI_DIGEST_API 后可改为任意本机 HTTP 上游。
function requestStdio<T>(body: object, timeoutMs: number): Promise<T> {
  return new Promise((resolve, reject) => {
    try {
      // 测试宿主没有 dataDir，回退到 NSH 自己的构建目录。
      const child = process.spawn("wechatcli-digest", [],
        { stdin: "pipe", timeoutMs, cwd: process.dataDir ? undefined : "${pluginDir}/.nsh" });
      let out = "";
      child.on("stdout", chunk => { out += chunk; });
      child.on("exit", ({ code, errorCode }) => {
        if (code !== 0) {
          reject(new Error(errorCode === "ETIMEDOUT" ? "本次操作超时，请重新检查进度。" : unavailable));
          return;
        }
        try { resolve(parseReply<T>(out)); }
        catch (error) { reject(error); }
      });
      void writeRequest(child, JSON.stringify(body) + "\n").catch(() => {
        reject(new Error(unavailable));
        try { child.kill(); } catch { /* 已退出 */ }
      });
    } catch (e) {
      const code = e && typeof e === "object" && "code" in e && typeof e.code === "string" ? e.code : "";
      reject(new Error(code === "ERR_ACCESS_DENIED" ? "小报服务缺少本地执行权限。" : unavailable));
    }
  });
}

export function request<T>(body: object, timeoutMs = 120000): Promise<T> {
  const url = endpoint();
  if (url === "") return Promise.reject(new Error("小报上游 API 仅支持本机回环地址。"));
  if (url) return requestHttp<T>(url, body, timeoutMs);
  return requestStdio<T>(body, timeoutMs);
}

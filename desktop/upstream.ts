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

export type SummaryProgress = { batch: number; chars: number; seconds: number };
type OnProgress = (progress: SummaryProgress) => void;

// 两条传输链路共享分帧逻辑。只接受一条最终结果，进度行或截断的结果不能算成功。
function replyStream<T>(progress?: OnProgress) {
  let pending = "";
  let final: { ok: boolean; error?: unknown } | undefined;
  const invalid = () => new Error("小报服务响应异常，请检查项目版本。");
  function line(text: string) {
    if (!text.trim()) return;
    if (final) throw invalid();
    let item;
    try { item = JSON.parse(text); } catch { throw invalid(); }
    if (item?.progress && progress) {
      const { batch, chars, seconds } = item.progress;
      if (![batch, chars, seconds].every(n => Number.isSafeInteger(n) && n >= 0) || !batch) throw invalid();
      progress({ batch, chars, seconds });
    } else {
      if (typeof item?.ok !== "boolean") throw invalid();
      final = item;
    }
  }
  return {
    push(chunk: string) {
      if (!progress) { pending += chunk; return; }
      let start = 0;
      for (let end = chunk.indexOf("\n"); end >= 0; end = chunk.indexOf("\n", start)) {
        line(pending + chunk.slice(start, end));
        pending = "";
        start = end + 1;
      }
      pending += chunk.slice(start);
    },
    finish() {
      line(pending);
      if (!final) throw invalid();
      if (!final.ok) throw new Error(serviceError(final.error));
      return final as T;
    },
  };
}

async function requestHttp<T>(url: string, body: object, progress?: OnProgress): Promise<T> {
  const stream = replyStream<T>(progress);
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
      ...(progress ? {} : { signal: AbortSignal.timeout(120000) }),
    });
    if (response.status === 413) throw new RequestTooLarge();
    if (progress && response.body) {
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        stream.push(decoder.decode(chunk.value, { stream: true }));
      }
      stream.push(decoder.decode());
    } else stream.push(await response.text());
  } catch (error) {
    if (error instanceof RequestTooLarge) throw error;
    const name = error instanceof Error ? error.name : "";
    throw new Error(name === "TimeoutError" || name === "AbortError"
      ? "本次操作超时，请重新检查进度。"
      : "小报上游 API 连接失败，请确认服务地址和状态后重试。");
  }
  return stream.finish();
}

export class RequestTooLarge extends Error {
  constructor() { super("请求过大，请减少截图或压缩后重新选择。"); }
}

// NSH 最多排队 1 MiB。只重试未入队的块，绝不重发整个请求。
export async function writeRequest(child: { write(text: string): void; end(): void }, text: string, streaming = false) {
  const deadline = streaming ? Infinity : Date.now() + 30000;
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
function requestStdio<T>(body: object, progress?: OnProgress): Promise<T> {
  return new Promise((resolve, reject) => {
    try {
      // 测试宿主没有 dataDir，回退到 NSH 自己的构建目录。
      const child = process.spawn("wechatcli-digest", [],
        { stdin: "pipe", ...(progress ? {} : { timeoutMs: 120000 }), cwd: process.dataDir ? undefined : "${pluginDir}/.nsh" });
      const stream = replyStream<T>(progress);
      child.on("stdout", chunk => {
        try { stream.push(chunk); }
        catch (error) { reject(error); child.kill(); }
      });
      child.on("exit", ({ code, errorCode }) => {
        if (code !== 0) {
          reject(new Error(errorCode === "ETIMEDOUT" ? "本次操作超时，请重新检查进度。" : unavailable));
          return;
        }
        try { resolve(stream.finish()); }
        catch (error) { reject(error); }
      });
      void writeRequest(child, JSON.stringify(body) + "\n", !!progress).catch(() => {
        reject(new Error(unavailable));
        try { child.kill(); } catch { /* 已退出 */ }
      });
    } catch (e) {
      const code = e && typeof e === "object" && "code" in e && typeof e.code === "string" ? e.code : "";
      reject(new Error(code === "ERR_ACCESS_DENIED" ? "小报服务缺少本地执行权限。" : unavailable));
    }
  });
}

export function request<T>(body: { op: string; [key: string]: unknown }, onProgress?: OnProgress): Promise<T> {
  const url = endpoint();
  if (url === "") return Promise.reject(new Error("小报上游 API 仅支持本机回环地址。"));
  // 生成即使不显示进度也不能受普通查询的超时限制。
  const progress = body.op === "generate" ? onProgress ?? (() => {}) : undefined;
  const payload = progress ? { ...body, stream: true } : body;
  if (url) return requestHttp<T>(url, payload, progress);
  return requestStdio<T>(payload, progress);
}

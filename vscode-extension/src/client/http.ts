import { request as httpRequest, type ClientRequest } from "node:http";
import { request as httpsRequest } from "node:https";

export class HttpTimeoutError extends Error {
  public override readonly name = "HttpTimeoutError";
}

export class HttpResponseTooLargeError extends Error {
  public override readonly name = "HttpResponseTooLargeError";
}

export type HttpTransport = "auto" | "fetch" | "node:http";

export interface MantisHttpResponse {
  readonly status: number;
  readonly ok: boolean;
  json<T = unknown>(): Promise<T>;
  text(): Promise<string>;
  arrayBuffer(): Promise<ArrayBuffer>;
}

const MAX_RESPONSE_BYTES = 8 * 1024 * 1024;

class BufferedHttpResponse implements MantisHttpResponse {
  public readonly ok: boolean;

  public constructor(public readonly status: number, private readonly body: Buffer) {
    this.ok = status >= 200 && status < 300;
  }

  public async json<T = unknown>(): Promise<T> {
    return JSON.parse(await this.text()) as T;
  }

  public async text(): Promise<string> {
    return this.body.toString("utf8");
  }

  public async arrayBuffer(): Promise<ArrayBuffer> {
    return Uint8Array.from(this.body).buffer;
  }
}

function inputUrl(input: RequestInfo | URL): URL {
  if (input instanceof URL) return input;
  if (typeof input === "string") return new URL(input);
  return new URL(input.url);
}

function loopbackUrl(input: RequestInfo | URL): URL | undefined {
  const target = inputUrl(input);
  if (target.protocol !== "http:" && target.protocol !== "https:") return undefined;
  const host = target.hostname.toLowerCase();
  return host === "127.0.0.1" || host === "localhost" || host === "::1" ? target : undefined;
}

export function transportFor(input: RequestInfo | URL): "fetch" | "node:http" {
  return loopbackUrl(input) ? "node:http" : "fetch";
}

function headerRecord(headers: HeadersInit | undefined): Record<string, string> {
  if (!headers) return {};
  if (Array.isArray(headers)) return Object.fromEntries(headers.map(([key, value]) => [key, String(value)]));
  if (typeof Headers !== "undefined" && headers instanceof Headers) {
    const result: Record<string, string> = {};
    headers.forEach((value, key) => { result[key] = value; });
    return result;
  }
  return Object.fromEntries(Object.entries(headers).map(([key, value]) => [key, String(value)]));
}

function requestBody(body: BodyInit | null | undefined): Buffer | undefined {
  if (body === undefined || body === null) return undefined;
  if (typeof body === "string") return Buffer.from(body, "utf8");
  if (body instanceof Uint8Array) return Buffer.from(body);
  if (body instanceof ArrayBuffer) return Buffer.from(new Uint8Array(body));
  if (typeof URLSearchParams !== "undefined" && body instanceof URLSearchParams) return Buffer.from(body.toString(), "utf8");
  return Buffer.from(String(body), "utf8");
}

function abortedError(): DOMException {
  return new DOMException("The operation was aborted.", "AbortError");
}

async function requestLoopback(input: RequestInfo | URL, init: RequestInit, timeoutMs: number): Promise<MantisHttpResponse> {
  const target = loopbackUrl(input);
  if (!target) throw new Error("Mantis HTTP transport only permits loopback destinations.");
  const body = requestBody(init.body);
  const headers = headerRecord(init.headers);
  if (body && !Object.keys(headers).some((key) => key.toLowerCase() === "content-length")) headers["content-length"] = String(body.length);
  const requestOptions = {
    protocol: target.protocol,
    hostname: target.hostname,
    port: target.port ? Number(target.port) : target.protocol === "https:" ? 443 : 80,
    path: `${target.pathname || "/"}${target.search}`,
    method: String(init.method ?? "GET").toUpperCase(),
    headers,
  };
  const requestFactory = target.protocol === "https:" ? httpsRequest : httpRequest;

  return await new Promise<MantisHttpResponse>((resolve, reject) => {
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let request: ClientRequest | undefined;
    const cleanup = (): void => {
      if (timer) clearTimeout(timer);
      init.signal?.removeEventListener("abort", onAbort);
    };
    const settle = (callback: () => void): void => {
      if (settled) return;
      settled = true;
      cleanup();
      callback();
    };
    const fail = (error: unknown): void => settle(() => { request?.destroy(); reject(error); });
    const onAbort = (): void => fail(abortedError());

    if (init.signal?.aborted) {
      onAbort();
      return;
    }
    request = requestFactory(requestOptions, (response) => {
      const chunks: Buffer[] = [];
      let size = 0;
      response.on("data", (chunk: Buffer | string) => {
        const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
        size += buffer.length;
        if (size > MAX_RESPONSE_BYTES) {
          fail(new HttpResponseTooLargeError(`HTTP response exceeded ${MAX_RESPONSE_BYTES} bytes.`));
          return;
        }
        chunks.push(buffer);
      });
      response.on("end", () => settle(() => resolve(new BufferedHttpResponse(response.statusCode ?? 0, Buffer.concat(chunks)))));
      response.on("error", (error) => fail(error));
    });
    request.setTimeout(timeoutMs, () => fail(new HttpTimeoutError(`HTTP request timed out after ${timeoutMs}ms.`)));
    request.on("error", (error) => fail(error));
    init.signal?.addEventListener("abort", onAbort, { once: true });
    timer = setTimeout(() => fail(new HttpTimeoutError(`HTTP request timed out after ${timeoutMs}ms.`)), timeoutMs);
    if (body) request.write(body);
    request.end();
  });
}

/**
 * Use native node:http for loopback Mantis traffic. VS Code's embedded fetch
 * implementation has been observed to hang on the same loopback endpoint
 * that native node:http and external clients can reach. Non-loopback URLs
 * retain fetch, while forced native transport rejects non-loopback targets.
 */
export async function fetchWithTimeout(input: RequestInfo | URL, init: RequestInit = {}, timeoutMs = 30_000, transport: HttpTransport = "auto"): Promise<MantisHttpResponse> {
  const selected = transport === "auto" ? transportFor(input) : transport;
  if (selected === "node:http") return requestLoopback(input, init, timeoutMs);

  const controller = new AbortController();
  let rejectExternal: ((reason?: unknown) => void) | undefined;
  const externalCancellation = new Promise<MantisHttpResponse>((_, reject) => { rejectExternal = reject; });
  const onAbort = (): void => {
    controller.abort();
    rejectExternal?.(abortedError());
  };
  if (init.signal?.aborted) onAbort();
  else init.signal?.addEventListener("abort", onAbort, { once: true });
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<MantisHttpResponse>((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new HttpTimeoutError(`HTTP request timed out after ${timeoutMs}ms.`));
    }, timeoutMs);
  });
  try {
    const request = fetch(input, { ...init, signal: controller.signal });
    return await Promise.race([request, timeout, externalCancellation]) as MantisHttpResponse;
  } finally {
    if (timer) clearTimeout(timer);
    init.signal?.removeEventListener("abort", onAbort);
  }
}

export class HttpTimeoutError extends Error {
  public override readonly name = "HttpTimeoutError";
}

/**
 * AbortSignal is advisory in some embedded runtimes. Promise.race is the
 * hard deadline that guarantees Mantis startup cannot wait forever for fetch.
 */
export async function fetchWithTimeout(input: RequestInfo | URL, init: RequestInit = {}, timeoutMs = 30_000): Promise<Response> {
  const controller = new AbortController();
  let rejectExternal: ((reason?: unknown) => void) | undefined;
  const externalCancellation = new Promise<Response>((_, reject) => {
    rejectExternal = reject;
  });
  const onAbort = () => {
    controller.abort();
    rejectExternal?.(new DOMException("The operation was aborted.", "AbortError"));
  };
  if (init.signal?.aborted) onAbort();
  else init.signal?.addEventListener("abort", onAbort, { once: true });
  let timer: ReturnType<typeof setTimeout> | undefined;
  const request = fetch(input, { ...init, signal: controller.signal });
  const timeout = new Promise<Response>((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new HttpTimeoutError(`HTTP request timed out after ${timeoutMs}ms.`));
    }, timeoutMs);
  });
  try {
    return await Promise.race([request, timeout, externalCancellation]);
  } finally {
    if (timer) clearTimeout(timer);
    init.signal?.removeEventListener("abort", onAbort);
  }
}

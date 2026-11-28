export const TOKEN_KEY = "internship-session-token";
export function backendUrl(
  raw = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000",
) {
  const url = new URL(raw);
  if (
    url.protocol !== "http:" ||
    !["127.0.0.1", "localhost"].includes(url.hostname) ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    url.pathname !== "/"
  )
    throw new Error(
      "Backend must be a local HTTP origin without credentials, path, or query.",
    );
  return url.origin;
}
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
export function apiTarget(path: string) {
  // Validate the configured origin even in proxy mode so a malformed
  // NEXT_PUBLIC_BACKEND_URL still fails closed instead of being ignored.
  const origin = backendUrl();
  return process.env.NEXT_PUBLIC_API_PROXY === "1" ? path : origin + path;
}
export function getToken() {
  return typeof window === "undefined"
    ? ""
    : sessionStorage.getItem(TOKEN_KEY) || "";
}
export async function request<T>(
  path: string,
  init: RequestInit = {},
  blob = false,
): Promise<T> {
  if (
    !path.startsWith("/api/") ||
    path.includes("://") ||
    path.includes("?token")
  )
    throw new Error("Invalid API path");
  const token = getToken();
  if (!token)
    throw new ApiError(
      403,
      "Connect your session in Settings to load local data.",
    );
  const headers = new Headers(init.headers);
  headers.set("x-session-token", token);
  if (init.body && !(init.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(apiTarget(path), {
      ...init,
      headers,
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
    });
  } catch {
    throw new Error(
      "Cannot reach the local backend. Check that it is running on the configured origin.",
    );
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    if (response.status === 422 && Array.isArray(body.detail)) {
      const fields = body.detail
        .map((item: { loc?: unknown[] }) =>
          Array.isArray(item?.loc) ? String(item.loc[item.loc.length - 1]) : "",
        )
        .filter(Boolean);
      if (fields.length)
        throw new ApiError(
          response.status,
          "Invalid value for " + fields.join(", "),
        );
    }
    const detail =
      typeof body.detail === "string"
        ? body.detail
        : JSON.stringify(body.detail || "Request failed");
    throw new ApiError(
      response.status,
      response.status === 403
        ? "Session rejected. Paste the current backend token in Settings."
        : `${response.status}: ${detail}`,
    );
  }
  if (response.status === 204) return undefined as T;
  return (blob ? response.blob() : response.json()) as Promise<T>;
}
export const send = <T>(path: string, body: unknown, method = "POST") =>
  request<T>(path, { method, body: JSON.stringify(body) });
export function query(values: Record<string, string | number | boolean>) {
  return new URLSearchParams(
    Object.entries(values)
      .filter(([, v]) => v !== "")
      .map(([k, v]) => [k, String(v)]),
  ).toString();
}
export function safeLink(value: string) {
  try {
    const u = new URL(value);
    return ["http:", "https:"].includes(u.protocol) ? u.href : undefined;
  } catch {
    return undefined;
  }
}
export async function downloadDocument(id: number, format: string) {
  if (!["pdf", "docx"].includes(format))
    throw new Error("Unsupported document format");
  const blob = await request<Blob>(
    `/api/documents/${id}/download/${format}`,
    {},
    true,
  );
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `document-${id}.${format}`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

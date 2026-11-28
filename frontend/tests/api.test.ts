import { beforeEach, expect, it, vi } from "vitest";
import {
  backendUrl,
  downloadDocument,
  query,
  request,
  safeLink,
  send,
  TOKEN_KEY,
} from "../lib/api";
beforeEach(() => {
  sessionStorage.setItem(TOKEN_KEY, "local-test-token");
});
it("requires a token without making a network request", async () => {
  sessionStorage.clear();
  const fetcher = vi.spyOn(globalThis, "fetch");
  await expect(request("/api/jobs")).rejects.toThrow("Settings");
  expect(fetcher).not.toHaveBeenCalled();
});
it("uses a header, omits cookies, and never adds the token to the URL", async () => {
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(new Response("[]"));
  await request("/api/jobs?company=ACME");
  const [url, init] = fetcher.mock.calls[0];
  expect(url).toBe("http://127.0.0.1:8000/api/jobs?company=ACME");
  expect(new Headers(init?.headers).get("x-session-token")).toBe(
    "local-test-token",
  );
  expect(init).toMatchObject({
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
  });
});
it("preserves structured backend conflict and validation errors", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(
      JSON.stringify({ detail: "Approval requires dedicated gate" }),
      { status: 409 },
    ),
  );
  await expect(
    send("/api/applications/1", { status: "Approved" }, "PATCH"),
  ).rejects.toThrow("409: Approval requires dedicated gate");
});
it("drops empty query values and names invalid fields in 422 errors", async () => {
  expect(query({ a: "", b: "1" })).toBe("b=1");
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(
      JSON.stringify({
        detail: [{ loc: ["query", "min_score"], msg: "Input should be a valid number" }],
      }),
      { status: 422 },
    ),
  );
  await expect(request("/api/jobs?min_score=")).rejects.toThrow(
    "Invalid value for min_score",
  );
});
it("accepts queued responses and empty deletes", async () => {
  vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(
      new Response('{"queued":true,"task_id":7}', { status: 202 }),
    )
    .mockResolvedValueOnce(new Response(null, { status: 204 }));
  expect(await send("/api/jobs/1/documents", { kind: "cv" })).toEqual({
    queued: true,
    task_id: 7,
  });
  expect(
    await request("/api/profile/facts/1", { method: "DELETE" }),
  ).toBeUndefined();
});
it("does not set JSON content type for a multipart CV", async () => {
  const f = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}"));
  await request("/api/profile/cv", { method: "POST", body: new FormData() });
  expect(new Headers(f.mock.calls[0][1]?.headers).has("content-type")).toBe(
    false,
  );
});
it("restricts backend origins and posting links", () => {
  for (const u of [
    "https://example.com",
    "http://127.0.0.1:8000/?token=secret",
    "http://user:pass@localhost:8000",
    "http://localhost:8000/api",
  ])
    expect(() => backendUrl(u)).toThrow();
  expect(backendUrl("http://localhost:8000")).toBe("http://localhost:8000");
  expect(safeLink("javascript:alert(1)")).toBeUndefined();
});
it("fetches a document blob with authentication before downloading", async () => {
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(new Response(new Blob(["PDF"])));
  Object.defineProperty(URL, "createObjectURL", {
    value: vi.fn(() => "blob:local-document"),
    configurable: true,
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    value: vi.fn(),
    configurable: true,
  });
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  await downloadDocument(12, "pdf");
  expect(fetcher.mock.calls[0][0]).toBe(
    "http://127.0.0.1:8000/api/documents/12/download/pdf",
  );
  expect(click).toHaveBeenCalled();
  expect(URL.createObjectURL).toHaveBeenCalled();
});
it("uses a relative /api path when the server enables the proxy", async () => {
  vi.stubEnv("NEXT_PUBLIC_API_PROXY", "1");
  try {
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response("[]"));
    await request("/api/jobs?company=ACME");
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe("/api/jobs?company=ACME");
    expect(new Headers(init?.headers).get("x-session-token")).toBe(
      "local-test-token",
    );
  } finally {
    vi.unstubAllEnvs();
  }
});
it("downloads an authenticated blob through the relative proxy", async () => {
  vi.stubEnv("NEXT_PUBLIC_API_PROXY", "1");
  try {
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response(new Blob(["PDF"])));
    Object.defineProperty(URL, "createObjectURL", {
      value: vi.fn(() => "blob:proxy-document"),
      configurable: true,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      value: vi.fn(),
      configurable: true,
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    await downloadDocument(12, "pdf");
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe("/api/documents/12/download/pdf");
    expect(new Headers(init?.headers).get("x-session-token")).toBe(
      "local-test-token",
    );
  } finally {
    vi.unstubAllEnvs();
  }
});
it("keeps the absolute loopback origin when the proxy flag is off", async () => {
  vi.stubEnv("NEXT_PUBLIC_API_PROXY", "0");
  try {
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response("[]"));
    await request("/api/jobs?company=ACME");
    expect(fetcher.mock.calls[0][0]).toBe(
      "http://127.0.0.1:8000/api/jobs?company=ACME",
    );
  } finally {
    vi.unstubAllEnvs();
  }
});

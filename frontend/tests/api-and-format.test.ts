import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { ApiError, apiFetch, buildQueryString } from "../src/lib/api.ts";
import {
  formatCompactNumber,
  formatCurrency,
  formatLatency,
  formatNumber,
  formatPercent,
  providerLabel,
} from "../src/lib/format.ts";

describe("format utilities", () => {
  it("formats currency with appropriate sub-cent precision", () => {
    assert.equal(formatCurrency("1.90000000", "USD"), "$1.90");
    assert.equal(formatCurrency("0.00045000", "USD"), "$0.00045");
    assert.equal(formatCurrency(null, "USD"), "—");
  });

  it("formats token numbers, compact numbers, percents, latency, and provider labels", () => {
    assert.equal(formatNumber(1234567), "1,234,567");
    assert.equal(formatCompactNumber(1500), "1.5K");
    assert.equal(formatPercent("0.8250"), "82.5%");
    assert.equal(formatLatency(420), "420ms");
    assert.equal(formatLatency(1450), "1.45s");
    assert.equal(providerLabel("gemini"), "Google Gemini");
    assert.equal(providerLabel("anthropic"), "Anthropic");
  });
});

describe("apiFetch & buildQueryString", () => {
  it("omits null, undefined, and empty string parameters", () => {
    assert.equal(
      buildQueryString({ provider: "openai", model_name: "", limit: 50, offset: undefined }),
      "?provider=openai&limit=50",
    );
    assert.equal(buildQueryString({ a: null, b: "" }), "");
  });

  it("sends credentials=include and parses JSON responses and FastAPI errors", async () => {
    const originalFetch = globalThis.fetch;
    let capturedInit: RequestInit | undefined;
    try {
      globalThis.fetch = (async (_input: URL | RequestInfo, init?: RequestInit) => {
        capturedInit = init;
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }) as typeof fetch;

      const data = await apiFetch<{ status: string }>("/health", {}, "http://localhost:8000/api/v1");
      assert.deepEqual(data, { status: "ok" });
      assert.equal(capturedInit?.credentials, "include");
      assert.equal(new Headers(capturedInit?.headers).get("X-Requested-With"), null);

      globalThis.fetch = (async (_input: URL | RequestInfo, init?: RequestInit) => {
        capturedInit = init;
        return new Response(JSON.stringify({ detail: "Invalid email or password" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        });
      }) as typeof fetch;

      await assert.rejects(
        () => apiFetch("/auth/login", { method: "POST", body: "{}" }, "http://localhost:8000/api/v1"),
        (err: unknown) => err instanceof ApiError && err.status === 401 && err.detail === "Invalid email or password",
      );
      assert.equal(
        new Headers(capturedInit?.headers).get("X-Requested-With"),
        "XMLHttpRequest",
      );

      globalThis.fetch = (async (_input: URL | RequestInfo, init?: RequestInit) => {
        capturedInit = init;
        return new Response(null, { status: 204 });
      }) as typeof fetch;
      const empty = await apiFetch<void>("/auth/logout", { method: "POST" }, "http://localhost:8000/api/v1");
      assert.equal(empty, undefined);
      assert.equal(
        new Headers(capturedInit?.headers).get("X-Requested-With"),
        "XMLHttpRequest",
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});

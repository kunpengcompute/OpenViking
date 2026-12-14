import { afterEach, expect, it, vi } from "vitest";
import type { HttpTransport } from "../../adapters/http-transport.js";
import contextEnginePlugin from "../../index.js";
import { OpenVikingClient } from "../../client.js";

let transport: HttpTransport;

function api(config: Record<string, unknown> = {}) {
  const tools = new Map<string, any>();
  contextEnginePlugin.register({
    pluginConfig: config,
    openVikingTransport: (url: string, init: RequestInit) => transport(url, init),
    logger: { info() {}, warn() {}, error() {}, debug() {} },
    registerTool(factory: any, options: { name: string }) { tools.set(options.name, factory); },
    registerCommand() {}, registerService() {}, registerContextEngine() {},
    registerGatewayMethod() {}, on() {},
  } as any);
  const factory = tools.get("ov_find_evidence");
  expect(factory).toBeTypeOf("function");
  return factory({ sessionId: "session-1", senderId: "alice" });
}

function response(result: unknown) {
  return new Response(JSON.stringify(result), { headers: { "Content-Type": "application/json" } });
}

afterEach(() => { vi.restoreAllMocks(); });

it("declares question as a compatible query alias without requiring query", () => {
  const { parameters } = api();
  expect(parameters.type).toBe("object");
  expect(parameters.properties.query).toMatchObject({ type: "string", minLength: 1 });
  expect(parameters.properties.question).toMatchObject({ type: "string", minLength: 1 });
  expect(parameters.required ?? []).not.toContain("query");
  expect(parameters.anyOf).toEqual([{ required: ["query"] }, { required: ["question"] }]);
});

it.each([
  { params: { question: "  When did I move?  " }, query: "When did I move?", limit: 50 },
  { params: { question: "  When did I move?  ", limit: 20 }, query: "When did I move?", limit: 20 },
  { params: { query: "  canonical query  ", question: "alias query" }, query: "canonical query", limit: 50 },
])("normalizes $params into one evidence request", async ({ params, query, limit }) => {
  const findEvidence = vi.spyOn(OpenVikingClient.prototype, "findEvidence")
    .mockResolvedValue({ n_evidence: 0, evidence: [], facts: [] });
  await api().execute("call", params);
  expect(findEvidence).toHaveBeenCalledExactlyOnceWith(query, limit);
});

it.each([{}, { question: "   " }, { query: "   " }, { question: 123 }])("rejects an invalid query %j before making any request", async params => {
  const fetch = vi.fn(); transport = fetch;
  await expect(api().execute("call", params)).rejects.toThrow(/query/);
  expect(fetch).not.toHaveBeenCalled();
});

it("removes redundant fields while preserving source links, distinct fact metadata and the client response", async () => {
  const fact = { subject: "alice", predicate: "moved", object: "home", source_turn_ids: ["m1"], quantity: 0, event_time: "2023-05-07" };
  const distinct = { ...fact, recorded_at: "2023-05-09", speaker: "bob", source_role: "assistant", source_speaker: "bob" };
  const source = {
    n_evidence: 1,
    evidence: [{ episode: "s1", turn: 1, source_id: "m1", uri: "viking://user/alice/sessions/s1", speaker: "alice", role: "user", date: "2023-05-08", text: "I moved yesterday.", keys: ["moved", "yesterday"], ents: ["alice"] }],
    facts: [
      { ...fact, id: "internal", scope: null, time_expression: null, recorded_at: "2023-05-08", speaker: "user", source_speaker: "alice", source_role: "user" },
      distinct,
    ],
    diagnostics: { selected_ids: ["s1:1"] },
  };
  const original = structuredClone(source);
  vi.spyOn(OpenVikingClient.prototype, "findEvidence").mockResolvedValue(source);
  const result = await api().execute("call", { query: "When did I move?" });
  const { keys: _keys, ents: _ents, uri: _uri, ...message } = original.evidence[0]!;
  expect(JSON.parse(result.content[0].text)).toEqual({ evidence: [message], facts: [fact, distinct] });
  expect(result).not.toHaveProperty("details");
  expect(source).toEqual(original);
});

it.each([
  { limit: undefined, expectedLimit: 50 },
  { limit: 6, expectedLimit: 6 },
])("enables all evidence channels with limit $expectedLimit and preserves source messages", async ({ limit, expectedLimit }) => {
  const requests: Array<{ url: string; init: RequestInit }> = [];
  transport = async (url: string, init: RequestInit) => {
    requests.push({ url, init });
    if (url.endsWith("/health")) return response({ status: "ok", deterministic_extract_enabled: true });
    return response({ status: "ok", result: {
      n_evidence: 2,
      evidence: [
        { episode: "s1", turn: 1, source_id: "m1", uri: "viking://user/alice/sessions/s1", speaker: "alice", date: "2023-05-08", text: "I moved yesterday." },
        { episode: "s1", turn: 2, source_id: "m2", uri: "viking://user/alice/sessions/s1", speaker: "assistant", date: "2023-05-08", text: "Where did you move?" },
      ], facts: [], diagnostics: { selected_ids: ["s1:1", "s1:2"] },
    } });
  };
  const tool = api({ baseUrl: "http://localhost:1933", apiKey: "test", accountId: "a", userId: "alice" });
  const result = await tool.execute("call-1", { query: "  When did I move?  ", limit });
  expect(requests.map(r => r.url)).toEqual(["http://localhost:1933/health", "http://localhost:1933/api/v1/search/find_evidence"]);
  expect(JSON.parse(String(requests[1]!.init.body))).toMatchObject({
    query: "When did I move?",
    strategy: "coverage",
    top_k: expectedLimit,
    use_semantic: true,
    use_memories: true,
    use_events: true,
    use_graph: true,
  });
  expect(JSON.parse(String(requests[1]!.init.body))).not.toHaveProperty("target_uri");
  expect(new Headers(requests[1]!.init.headers).get("X-OpenViking-User")).toBe("alice");
  expect(new Headers(requests[1]!.init.headers).get("X-API-Key")).toBe("test");
  expect(result.content[0].text).toContain("I moved yesterday.");
  expect(result.content[0].text).toContain("Where did you move?");
  expect(result.content[0].text).toContain("m1");
  expect(result.content[0].text).toContain("2023-05-08");
  expect(JSON.parse(result.content[0].text).evidence).toHaveLength(2);
  expect(result).not.toHaveProperty("details");
});

it.each([false, undefined])("does not call evidence when the server switch is %s", async enabled => {
  const urls: string[] = [];
  transport = async (url: string) => { urls.push(url); return response({ status: "ok", deterministic_extract_enabled: enabled }); };
  const result = await api().execute("call", { query: "my past activities" });
  expect(urls).toHaveLength(1);
  expect(urls[0]).toMatch(/\/health$/);
  expect(result.isError).toBe(true);
  expect(result.content[0].text).toContain("memory_recall");
});

it.each(["sender", "assistant"])("does not widen %s peer scope to user-wide evidence", async peer_role => {
  const fetch = vi.fn(); transport = fetch;
  const result = await api({ peer_role }).execute("call", { query: "my past activities" });
  expect(result.isError).toBe(true);
  expect(fetch).not.toHaveBeenCalled();
});

it("propagates server errors rather than reporting no evidence", async () => {
  transport = async (url: string) => url.endsWith("/health")
    ? response({ status: "ok", deterministic_extract_enabled: true })
    : new Response(JSON.stringify({ status: "error", error: { code: "FORBIDDEN", message: "denied" } }), { status: 403 });
  await expect(api().execute("call", { query: "past activities" })).rejects.toThrow("FORBIDDEN");
});

it("rejects invalid limits before making any request", async () => {
  const fetch = vi.fn(); transport = fetch;
  await expect(api().execute("call", { query: "past activities", limit: 0 })).rejects.toThrow(/limit/i);
  expect(fetch).not.toHaveBeenCalled();
});

it("defaults direct evidence client requests to 50 source messages", async () => {
  const requests: Array<{ url: string; init: RequestInit }> = [];
  const transport: HttpTransport = async (url, init) => {
    requests.push({ url, init });
    return url.endsWith("/health")
      ? response({ status: "ok", deterministic_extract_enabled: true })
      : response({ status: "ok", result: { evidence: [], facts: [] } });
  };
  const client = new OpenVikingClient("http://localhost:1933", "", "agent", 5000,
    undefined, undefined, undefined, { transport });
  await client.findEvidence("past activities");
  expect(JSON.parse(String(requests[1]!.init.body))).toMatchObject({ top_k: 50 });
});

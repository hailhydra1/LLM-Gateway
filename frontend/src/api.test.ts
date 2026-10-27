import { ApiError, sendChat, setOutage, waitForServer } from "./api";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

afterEach(() => vi.unstubAllGlobals());

describe("api", () => {
  it("posts the prompt and session id as JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json({ source: "live" }));
    vi.stubGlobal("fetch", fetchMock);
    await sendChat("hello", "session-12345");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/demo/chat");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ prompt: "hello", session_id: "session-12345" });
  });

  it("posts the outage switch", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json({ enabled: true, expires_in_s: 300, notice: null }));
    vi.stubGlobal("fetch", fetchMock);
    expect((await setOutage("session-12345", true)).enabled).toBe(true);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      session_id: "session-12345",
      enabled: true,
    });
  });

  it("turns an error envelope into an ApiError with the server's message", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(json({ error: { message: "prompt: too long" } }, 400)),
    );
    await expect(sendChat("x", "session-12345")).rejects.toMatchObject({
      message: "prompt: too long",
      status: 400,
    });
  });

  it("reports an unreachable server as status 0", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const err = await sendChat("x", "session-12345").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(0);
  });

  it("keeps polling /health until the server wakes up", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("down"))
      .mockRejectedValueOnce(new TypeError("down"))
      .mockResolvedValue(json({ status: "ok" }));
    vi.stubGlobal("fetch", fetchMock);
    const failed = vi.fn();
    expect(await waitForServer({ retryMs: 1, onAttemptFailed: failed })).toBe(true);
    expect(failed).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("gives up after maxAttempts", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("down"));
    vi.stubGlobal("fetch", fetchMock);
    expect(await waitForServer({ retryMs: 1, maxAttempts: 3 })).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});

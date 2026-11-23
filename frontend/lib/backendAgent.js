import { Agent } from "undici";

// Node's default fetch (undici) client aborts a request after ~5 minutes of
// no data (UND_ERR_HEADERS_TIMEOUT / UND_ERR_BODY_TIMEOUT) — too short for a
// large local LLM (qwen2.5:72b) generating a full non-streamed JSON reply on
// a big document/spreadsheet. This agent removes that cap so the request
// waits as long as the backend's own timeout (30 min) allows instead.
export const longTimeoutAgent = new Agent({ headersTimeout: 0, bodyTimeout: 0 });

import { describe, expect, it } from "vitest";
import { isConnectionRequiredError } from "./connection-error";

describe("isConnectionRequiredError", () => {
  it("recognizes a workflow error from an independently built hosted SDK", () => {
    const error = Object.assign(new Error("Connect"), {
      name: "ConnectionRequiredError", kind: "integration", connectionId: "directory",
    });
    expect(isConnectionRequiredError(error)).toBe(true);
    expect(isConnectionRequiredError({ ...error })).toBe(false);
    expect(isConnectionRequiredError(Object.assign(error, { kind: "unknown" }))).toBe(false);
    expect(isConnectionRequiredError(Object.assign(error, { kind: "mcp_server", connectionId: "" }))).toBe(false);
  });
});

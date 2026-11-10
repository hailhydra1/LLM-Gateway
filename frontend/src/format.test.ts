import { formatCost, formatLatency, formatPercent, formatTokens } from "./format";

describe("format", () => {
  it("shows latency in ms below a second and seconds above", () => {
    expect(formatLatency(null)).toBe("—");
    expect(formatLatency(412)).toBe("412 ms");
    expect(formatLatency(1500)).toBe("1.5 s");
  });

  it("shows tiny costs with enough digits and zero as $0", () => {
    expect(formatCost(null)).toBe("—");
    expect(formatCost(0)).toBe("$0");
    expect(formatCost(0.000123)).toBe("$0.000123");
    expect(formatCost(0.5)).toBe("$0.5000");
  });

  it("shows token counts", () => {
    expect(formatTokens(12, 34)).toBe("12 in · 34 out");
  });
});

describe("formatPercent", () => {
  it("rounds a ratio to a whole percentage and shows a dash when there is none", () => {
    expect(formatPercent(0.5)).toBe("50%");
    expect(formatPercent(0.3333)).toBe("33%");
    expect(formatPercent(0)).toBe("0%");
    expect(formatPercent(null)).toBe("—");
  });
});

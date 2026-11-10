import "@testing-library/jest-dom/vitest";

// jsdom has no layout engine and no ResizeObserver, which Recharts' ResponsiveContainer needs.
// A do-nothing one is enough: the charts stay zero-sized, and tests assert on the text and tables.
class NoopResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= NoopResizeObserver;

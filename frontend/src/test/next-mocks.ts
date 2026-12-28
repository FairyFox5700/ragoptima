import { vi } from "vitest";

export const push = vi.fn();
export const replace = vi.fn();
export const searchParams = { current: new URLSearchParams() };

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace, back: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => "/explorer",
  useSearchParams: () => searchParams.current,
}));

vi.mock("next/dynamic", () => ({
  // The React Flow canvas needs real layout; component tests assert the accessible list instead.
  default: () => () => null,
}));

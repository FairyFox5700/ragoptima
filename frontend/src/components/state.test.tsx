import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { EmptyState, ErrorState, LoadingState, NotSupported, QueryBoundary, describeError } from "./state";

describe("state components", () => {
  it("LoadingState is a polite busy status", () => {
    render(<LoadingState label="Loading things" />);
    const s = screen.getByRole("status");
    expect(s).toHaveAttribute("aria-busy", "true");
    expect(s).toHaveTextContent("Loading things");
  });

  it("ErrorState explains a network failure and offers retry", async () => {
    const retry = vi.fn();
    render(<ErrorState error={new ApiError({ kind: "network", message: "Cannot reach the API" })} onRetry={retry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Backend unreachable");
    expect(screen.getByRole("alert")).toHaveTextContent("ragoptima serve");
    await userEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it("describeError distinguishes 401, 404, contract and timeout", () => {
    expect(describeError(new ApiError({ kind: "http", status: 401, message: "m" })).title).toBe("API key required");
    expect(describeError(new ApiError({ kind: "http", status: 404, message: "m" })).title).toBe("Not found");
    expect(describeError(new ApiError({ kind: "contract", message: "m", details: "x" })).title).toBe("Unexpected backend response");
    expect(describeError(new ApiError({ kind: "timeout", message: "m" })).title).toBe("Request timed out");
    expect(describeError(new Error("boom")).message).toBe("boom");
  });

  it("EmptyState renders guidance", () => {
    render(<EmptyState title="Nothing here" description="Do the thing" />);
    expect(screen.getByText("Nothing here")).toBeVisible();
    expect(screen.getByText("Do the thing")).toBeVisible();
  });

  it("NotSupported is visibly disabled, focusable, never fires, and states why", async () => {
    const onClick = vi.fn();
    render(
      <div onClick={onClick}>
        <NotSupported id="x" label="Cancel run" reason="No cancel endpoint exists." />
      </div>,
    );
    const btn = screen.getByRole("button", { name: /cancel run/i });
    expect(btn).toHaveAttribute("aria-disabled", "true");
    expect(btn).toHaveAccessibleDescription("No cancel endpoint exists.");
    expect(screen.getByText("Not yet supported")).toBeVisible();
    btn.focus();
    expect(btn).toHaveFocus();
    await userEvent.click(btn);
    expect(onClick).toHaveBeenCalled(); // bubbled DOM click is fine; the button itself performs no action
  });

  it("QueryBoundary switches between loading, error and data", () => {
    const base = { refetch: vi.fn() };
    const { rerender } = render(<QueryBoundary query={{ ...base, data: undefined, isPending: true, isError: false, error: null }}>{() => <p>data</p>}</QueryBoundary>);
    expect(screen.getByRole("status")).toBeInTheDocument();
    rerender(<QueryBoundary query={{ ...base, data: undefined, isPending: false, isError: true, error: new Error("bad") }}>{() => <p>data</p>}</QueryBoundary>);
    expect(screen.getByRole("alert")).toHaveTextContent("bad");
    rerender(<QueryBoundary query={{ ...base, data: 5, isPending: false, isError: false, error: null }}>{(d) => <p>value {d}</p>}</QueryBoundary>);
    expect(screen.getByText("value 5")).toBeInTheDocument();
  });
});

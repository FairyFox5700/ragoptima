import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Button, buttonVariants } from "./button";
import { Field, Input } from "./form";
import { Progress } from "./progress";
import { TableWrap } from "./table";

describe("ui primitives", () => {
  it("every button size carries a 44px minimum target", () => {
    for (const size of ["default", "sm", "icon"] as const) {
      const cls = buttonVariants({ size });
      expect(cls).toContain("min-h-11");
      expect(cls).toContain("min-w-11");
    }
  });
  it("Button defaults to type=button (no accidental form submits)", () => {
    render(<Button>Go</Button>);
    expect(screen.getByRole("button", { name: "Go" })).toHaveAttribute("type", "button");
  });
  it("Field wires label, hint and error to the control", () => {
    render(
      <Field id="f" label="Seed" hint="Pick one" error="Must be a number">
        {(a) => <Input {...a} />}
      </Field>,
    );
    const input = screen.getByLabelText("Seed");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAccessibleDescription("Pick one Must be a number");
    expect(screen.getByRole("alert")).toHaveTextContent("Must be a number");
  });
  it("Progress is an accessible progressbar without inline styles", () => {
    const { container } = render(<Progress value={3} max={12} label="Trials used" />);
    const bar = screen.getByRole("progressbar", { name: "Trials used" });
    expect(bar).toHaveAttribute("aria-valuenow", "3");
    expect(container.querySelector("[style]")).toBeNull();
    expect(container.querySelector("rect")).toHaveAttribute("width", "25");
  });
  it("wide-table wrapper is keyboard focusable and labelled", () => {
    render(<TableWrap label="Trials">x</TableWrap>);
    const r = screen.getByRole("region", { name: "Trials" });
    expect(r).toHaveAttribute("tabindex", "0");
  });
});

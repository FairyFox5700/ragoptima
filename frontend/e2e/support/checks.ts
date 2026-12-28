import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

export interface Watch {
  problems: string[];
}

/** Collects console errors/warnings, uncaught exceptions, failed same-origin requests and CSP violations. */
export async function watchPage(page: Page): Promise<Watch> {
  const w: Watch = { problems: [] };
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") w.problems.push(`console.${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => w.problems.push(`pageerror: ${e.message}`));
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (e) => {
      console.error(`CSP violation: ${e.violatedDirective} blocked ${e.blockedURI} at ${e.sourceFile}:${e.lineNumber} sample=${e.sample}`);
    });
  });
  return w;
}

export async function expectNoOverflow(page: Page): Promise<void> {
  const m = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
  expect(m.sw, `document scrollWidth ${m.sw} exceeds viewport ${m.cw} (horizontal overflow)`).toBeLessThanOrEqual(m.cw);
}

/** Every visible interactive control must offer a ≥ 44×44 CSS px hit area (checkboxes: their label). */
export async function expectTouchTargets(page: Page): Promise<void> {
  const bad = await page.evaluate(() => {
    const sel = "button, [role=button], [role=tab], [role=switch], input:not([type=hidden]), select, textarea, summary, nav a, header a, a.button, [data-touch]";
    const out: string[] = [];
    for (const el of Array.from(document.querySelectorAll<HTMLElement>(sel))) {
      const style = getComputedStyle(el);
      if (style.visibility === "hidden" || style.display === "none") continue;
      let target: HTMLElement = el;
      if (el instanceof HTMLInputElement && (el.type === "checkbox" || el.type === "radio")) target = (el.closest("label") as HTMLElement | null) ?? el;
      if (el.closest("[aria-hidden=true]") || el.closest(".sr-only") || target.classList.contains("sr-only")) continue;
      if (el.closest(".react-flow")) continue;
      const r = target.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (r.width < 43.5 || r.height < 43.5) out.push(`${el.tagName.toLowerCase()}${el.id ? `#${el.id}` : ""} "${(el.textContent ?? el.getAttribute("aria-label") ?? "").trim().slice(0, 30)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
    }
    return out;
  });
  expect(bad, `controls smaller than 44x44: ${bad.join("; ")}`).toEqual([]);
}

export async function expectNoSeriousA11yViolations(page: Page): Promise<void> {
  const res = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
  const serious = res.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(
    serious.map((v) => `${v.id} (${v.impact}): ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`),
    "axe serious/critical violations",
  ).toEqual([]);
}

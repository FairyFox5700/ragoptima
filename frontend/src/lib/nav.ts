export interface NavItem {
  href: string;
  label: string;
  short: string;
  group: "Monitor" | "Prepare" | "Run" | "Analyze";
  description: string;
}

/** The 11 product screens, in the order of the optimization workflow. */
export const NAV: readonly NavItem[] = [
  { href: "/", label: "Overview", short: "Overview", group: "Monitor", description: "Backend health, baseline quality and recent studies." },
  { href: "/applications", label: "Applications", short: "Apps", group: "Monitor", description: "The connected RAG application and what it can be tuned on." },
  { href: "/configuration", label: "Configuration Studio", short: "Config", group: "Prepare", description: "Browse the parameter registry and validate a configuration." },
  { href: "/datasets", label: "Dataset Studio", short: "Datasets", group: "Prepare", description: "Evaluation dataset partitions and quality checks." },
  { href: "/experiments/new", label: "Experiment Builder", short: "Builder", group: "Run", description: "Define objectives, search space and budget, then start a study." },
  { href: "/live", label: "Live Optimization", short: "Live", group: "Run", description: "Watch a running study trial by trial." },
  { href: "/explorer", label: "Experiment Explorer", short: "Explorer", group: "Analyze", description: "Trials, best configurations and the Pareto frontier." },
  { href: "/compare", label: "Comparison Studio", short: "Compare", group: "Analyze", description: "Baseline vs winner on the untouched holdout set." },
  { href: "/insights", label: "Parameter Insights", short: "Insights", group: "Analyze", description: "How each parameter relates to the score across trials." },
  { href: "/recommendations", label: "Recommendations", short: "Advice", group: "Analyze", description: "Evidence-backed verdict and approved export." },
  { href: "/reports", label: "Reports", short: "Reports", group: "Analyze", description: "Full study report with limitations." },
] as const;

export const NAV_GROUPS = ["Monitor", "Prepare", "Run", "Analyze"] as const;

export function activeNav(pathname: string): NavItem | undefined {
  return [...NAV].sort((a, b) => b.href.length - a.href.length).find((n) => (n.href === "/" ? pathname === "/" : pathname === n.href || pathname.startsWith(`${n.href}/`)));
}

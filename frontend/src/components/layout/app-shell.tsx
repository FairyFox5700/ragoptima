"use client";

import { useQueryClient } from "@tanstack/react-query";
import { KeyRound, Menu, Radar } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input, Label } from "@/components/ui/form";
import { OPEN_API_KEY_EVENT } from "@/components/state";
import { Badge } from "@/components/ui/badge";
import { useHealth } from "@/lib/api/hooks";
import { API_URL } from "@/lib/config";
import { activeNav, NAV, NAV_GROUPS } from "@/lib/nav";
import { apiKeyStore, demoStore, keyId, setCredentials, tenantStore } from "@/lib/stores";
import { DEMO_REQUEST } from "@/lib/demo";
import { cn } from "@/lib/utils";

function NavList({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  const current = activeNav(pathname);
  return (
    <nav aria-label="Primary" className="flex flex-col gap-4">
      {NAV_GROUPS.map((g) => (
        <div key={g}>
          <p className="px-3 pb-1 text-xs font-semibold uppercase tracking-wider text-white/60">{g}</p>
          <ul className="flex flex-col gap-0.5">
            {NAV.filter((n) => n.group === g).map((n) => {
              const active = current?.href === n.href;
              return (
                <li key={n.href}>
                  <Link
                    href={n.href}
                    onClick={onNavigate}
                    aria-current={active ? "page" : undefined}
                    className={cn(
                      "flex min-h-11 items-center rounded-lg px-3 text-sm font-medium text-white/85 hover:bg-white/10 focus-visible:outline-white",
                      active && "bg-white/15 text-white",
                    )}
                  >
                    {n.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function Brand() {
  return (
    <Link href="/" className="flex min-h-11 items-center gap-2 text-white focus-visible:outline-white">
      <Radar className="size-6" aria-hidden />
      <span className="text-lg font-semibold tracking-tight">RAGOptima</span>
    </Link>
  );
}

function StatusPill() {
  const health = useHealth();
  let label = "Checking backend…";
  let variant: "neutral" | "success" | "warning" | "destructive" = "neutral";
  if (health.isError) {
    label = "Backend unreachable";
    variant = "destructive";
  } else if (health.data) {
    label = health.data.status === "ok" ? `Backend ok · v${health.data.version}` : `Backend ${health.data.status}`;
    variant = health.data.status === "ok" ? "success" : "warning";
  }
  return (
    <Badge variant={variant} className="min-h-8 px-2.5 text-xs" role="status" aria-live="polite" data-testid="backend-status">
      {label}
    </Badge>
  );
}

function DemoSwitch() {
  const on = demoStore.use();
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      onClick={() => demoStore.set(!on)}
      className="inline-flex min-h-11 items-center gap-2 rounded-lg border border-input bg-card px-3 text-sm font-medium hover:bg-muted"
    >
      <span aria-hidden className={cn("inline-flex h-5 w-9 items-center rounded-full p-0.5 transition-colors", on ? "bg-primary justify-end" : "bg-input justify-start")}>
        <span className="size-4 rounded-full bg-white" />
      </span>
      Demo mode
    </button>
  );
}

function ApiKeyDialog() {
  const qc = useQueryClient();
  const current = apiKeyStore.use();
  const tenant = tenantStore.use();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [tenantValue, setTenantValue] = useState("");
  useEffect(() => {
    const onOpen = () => {
      setValue(apiKeyStore.get());
      setTenantValue(tenantStore.get());
      setOpen(true);
    };
    window.addEventListener(OPEN_API_KEY_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_API_KEY_EVENT, onOpen);
  }, []);
  /** A different key/tenant sees different data: drop every cached response instead of showing the old ones. */
  function apply(key: string, tenantLabel: string) {
    setCredentials(key, tenantLabel);
    void qc.resetQueries(); // back to initial state (cached data dropped) and active queries refetch with the new credentials
    setOpen(false);
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    apply(value, tenantValue);
  }
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (o) {
          setValue(current);
          setTenantValue(tenant);
        }
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline">
          <KeyRound aria-hidden /> API key{current ? " ✓" : ""}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogTitle className="text-lg font-semibold">Backend API key</DialogTitle>
        <DialogDescription className="text-sm text-muted-foreground">
          Needed when the backend runs with authentication (a platform API key, or the legacy <code>--api-key</code>). It is sent as <code>X-API-Key</code>, kept in this tab&apos;s session storage only (gone when the tab closes), and is never baked into the build. The tenant and your role come from the key itself.
        </DialogDescription>
        <form onSubmit={submit} className="flex flex-col gap-3">
          <Label htmlFor="api-key">X-API-Key</Label>
          <Input id="api-key" type="password" autoComplete="off" value={value} onChange={(e) => setValue(e.target.value)} />
          <Label htmlFor="tenant-label">Tenant label (optional)</Label>
          <Input id="tenant-label" autoComplete="off" value={tenantValue} onChange={(e) => setTenantValue(e.target.value)} placeholder="e.g. acme" />
          <p className="text-xs text-muted-foreground">
            Sent as <code>X-Tenant-ID</code> for gateways and logs, shown in the top bar, and used to keep this browser&apos;s remembered studies apart per tenant. The backend never trusts it: foreign tenants&apos; resources answer “not found”.
          </p>
          <div className="flex gap-2">
            <Button type="submit">Save</Button>
            <Button
              type="button"
              variant="outline"
              onClick={() => apply("", "")}
            >
              Clear
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function SessionChip() {
  const key = apiKeyStore.use();
  const tenant = tenantStore.use();
  if (!key && !tenant) return null;
  return (
    <Badge variant="outline" className="min-h-8 px-2.5 text-xs" data-testid="session-chip" title="Credentials live in this tab's session storage only">
      {tenant ? `tenant ${tenant}` : "tenant from key"}
      {key ? ` · key ${keyId(key) === "key" ? "set" : keyId(key)}` : " · no key"}
    </Badge>
  );
}

function SimulationBanner() {
  const health = useHealth();
  if (!health.data?.simulated) return null;
  return (
    <div role="note" className="border-b border-transparent bg-warning px-4 py-2 text-sm text-warning-foreground" data-testid="simulated-banner">
      <strong>Simulated data.</strong> The connected application is a synthetic legal-document RAG: retrieval, answers, latency and cost are simulated, not production measurements.
    </div>
  );
}

function DemoBanner() {
  const on = demoStore.use();
  if (!on) return null;
  return (
    <div role="note" className="border-b bg-accent px-4 py-2 text-sm text-accent-foreground" data-testid="demo-banner">
      <strong>Demo mode.</strong> Inputs are pinned for reproducibility ({DEMO_REQUEST.algorithm.toUpperCase()}, seed {DEMO_REQUEST.seed}, {DEMO_REQUEST.max_trials} trials, {DEMO_REQUEST.mode?.replace("_", "-")}). Every number is still fetched live from the backend at <code className="font-mono">{API_URL}</code>.
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const [navOpen, setNavOpen] = useState(false);
  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[16rem_minmax(0,1fr)]">
      <a href="#main" className="sr-only z-50 rounded-lg bg-card px-4 py-3 font-semibold focus:not-sr-only focus:fixed focus:left-2 focus:top-2">
        Skip to main content
      </a>
      <aside className="hidden bg-sidebar px-3 py-4 lg:block">
        <div className="sticky top-4 flex max-h-[calc(100dvh-2rem)] flex-col gap-5 overflow-y-auto">
          <div className="px-3">
            <Brand />
          </div>
          <NavList />
        </div>
      </aside>

      <div className="flex min-w-0 flex-col">
        <header className="border-b bg-card">
          <div className="flex items-center gap-2 px-3 py-2 sm:px-6">
            <div className="lg:hidden">
              <Dialog open={navOpen} onOpenChange={setNavOpen}>
                <DialogTrigger asChild>
                  <Button variant="outline" size="icon" aria-label="Open navigation">
                    <Menu className="size-5" aria-hidden />
                  </Button>
                </DialogTrigger>
                <DialogContent side="left" className="bg-sidebar text-white">
                  <DialogTitle className="sr-only">Navigation</DialogTitle>
                  <DialogDescription className="sr-only">Go to a screen</DialogDescription>
                  <div className="pt-2">
                    <Brand />
                  </div>
                  <NavList onNavigate={() => setNavOpen(false)} />
                </DialogContent>
              </Dialog>
            </div>
            <span className="text-base font-semibold tracking-tight lg:hidden">RAGOptima</span>
            <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
              <StatusPill />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 border-t px-3 py-2 sm:px-6">
            <DemoSwitch />
            <ApiKeyDialog />
            <SessionChip />
          </div>
        </header>
        <SimulationBanner />
        <DemoBanner />
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 px-3 py-5 sm:px-6 sm:py-6">
          {children}
        </main>
        <footer className="border-t px-3 py-3 text-xs text-muted-foreground sm:px-6">
          API: <code className="font-mono">{API_URL}</code> · Metrics shown are produced by the backend; nothing on these screens is hardcoded.
        </footer>
      </div>
    </div>
  );
}

"use client";

import { AlertTriangle, Ban, Inbox, Info, KeyRound, RefreshCw } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { isApiError, isMissingEndpoint } from "@/lib/api/errors";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";

export function PageHeader({ title, description, actions }: { title: string; description?: string; actions?: ReactNode }) {
  return (
    <div className="mb-5 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      <div className="min-w-0">
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {description ? <p className="mt-1 max-w-3xl text-sm text-muted-foreground">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap gap-2">{actions}</div> : null}
    </div>
  );
}

export function LoadingState({ label = "Loading", rows = 3, className }: { label?: string; rows?: number; className?: string }) {
  return (
    <div role="status" aria-live="polite" aria-busy="true" className={cn("flex flex-col gap-3", className)}>
      <span className="sr-only">{label}…</span>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className={cn("h-10", i === 0 && "h-14 w-2/3")} />
      ))}
    </div>
  );
}

export const OPEN_API_KEY_EVENT = "ragoptima:open-api-key";
const ROLE_FOR_PERMISSION: Record<string, string> = { read: "viewer", run: "operator", approve: "approver", manage: "admin" };
/** `role 'viewer' lacks permission 'run'` → the role that does have it. */
export function requiredRole(message: string): { permission: string; role: string } | null {
  const m = /lacks permission '([a-z_]+)'/.exec(message);
  const permission = m?.[1];
  return permission && ROLE_FOR_PERMISSION[permission] ? { permission, role: ROLE_FOR_PERMISSION[permission]! } : null;
}

export function describeError(error: unknown): { title: string; message: string; details?: string; hint?: string; code?: string; problems?: readonly string[]; auth?: 401 | 403; requestId?: string } {
  if (isApiError(error)) {
    const base = { message: error.message, details: error.details, code: error.code, problems: error.problems, requestId: error.requestId ?? undefined };
    switch (error.kind) {
      case "network":
        return { ...base, title: "Backend unreachable", hint: "Start it with `ragoptima serve --port 8000`, and make sure NEXT_PUBLIC_API_URL points to it (CORS must allow this origin, or use the /backend proxy)." };
      case "timeout":
        return { ...base, title: "Request timed out" };
      case "contract":
        return { ...base, title: "Unexpected backend response", hint: "The API version may differ from the one this UI was built for." };
      default:
        if (error.isUnauthorized) {
          return {
            ...base,
            auth: 401,
            title: "API key required",
            hint: "The backend requires authentication and did not accept the credentials sent (none, expired, revoked or wrong). Enter a valid key under “API key” in the top bar; it is kept in this tab's session storage only.",
          };
        }
        if (error.isForbidden && error.code === "forbidden") {
          const need = requiredRole(error.message);
          return {
            ...base,
            auth: 403,
            title: "Permission denied",
            hint: need
              ? `Your key is valid but its role cannot do this: it needs the “${need.role}” role (permission “${need.permission}”). Use a key with that role. Foreign tenants' resources are reported as “not found”, not as permission errors.`
              : "Your key is valid but its role cannot do this. Use a key with a higher role (viewer < operator < approver < admin).",
          };
        }
        if (error.isRateLimited) {
          return { ...base, title: "Rate limited", hint: error.retryAfterS ? `Too many requests. Try again in ${error.retryAfterS} s.` : "Too many requests. Wait a moment and try again." };
        }
        if (error.isNotFound) return { ...base, title: "Not found" };
        return { ...base, title: `Request failed${error.status ? ` (HTTP ${error.status})` : ""}` };
    }
  }
  return { title: "Something went wrong", message: error instanceof Error ? error.message : String(error) };
}

export function ErrorState({ error, onRetry, title, className }: { error: unknown; onRetry?: () => void; title?: string; className?: string }) {
  const d = describeError(error);
  return (
    <div role="alert" className={cn("flex flex-col gap-2 rounded-lg border border-destructive/40 bg-card p-4", className)}>
      <div className="flex items-start gap-2">
        <AlertTriangle className="mt-0.5 size-5 shrink-0 text-destructive" aria-hidden />
        <div className="min-w-0">
          <p className="font-semibold text-destructive">{d.auth || d.title === "Rate limited" ? d.title : (title ?? d.title)}</p>
          <p className="text-sm">{d.message}</p>
          {d.details ? <p className="mt-1 font-mono text-xs text-muted-foreground">{d.details}</p> : null}
          {d.problems && d.problems.length > 0 ? (
            <ul className="mt-1 list-disc pl-5 text-sm">
              {d.problems.slice(0, 20).map((p, i) => (
                <li key={i}>{p}</li>
              ))}
              {d.problems.length > 20 ? <li>… and {d.problems.length - 20} more</li> : null}
            </ul>
          ) : null}
          {d.hint ? <p className="mt-1 text-sm text-muted-foreground">{d.hint}</p> : null}
          {d.requestId && d.auth ? <p className="mt-1 font-mono text-xs text-muted-foreground">request id {d.requestId}</p> : null}
        </div>
      </div>
      {onRetry || d.auth === 401 ? (
        <div className="flex flex-wrap gap-2">
          {d.auth === 401 ? (
            <Button variant="secondary" size="sm" onClick={() => window.dispatchEvent(new CustomEvent(OPEN_API_KEY_EVENT))}>
              <KeyRound aria-hidden /> Enter API key
            </Button>
          ) : null}
          {onRetry ? (
            <Button variant="outline" size="sm" onClick={onRetry}>
              <RefreshCw aria-hidden /> Retry
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export function EmptyState({ title, description, action, className }: { title: string; description?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-start gap-2 rounded-lg border border-dashed bg-card p-5", className)}>
      <Inbox className="size-5 text-muted-foreground" aria-hidden />
      <p className="font-semibold">{title}</p>
      {description ? <div className="max-w-2xl text-sm text-muted-foreground">{description}</div> : null}
      {action}
    </div>
  );
}

const TONES = {
  info: "border-border bg-card",
  warning: "border-transparent bg-warning text-warning-foreground",
  success: "border-transparent bg-success text-success-foreground",
  danger: "border-destructive/40 bg-card",
} as const;

export function Callout({ tone = "info", title, children, className }: { tone?: keyof typeof TONES; title?: string; children: ReactNode; className?: string }) {
  return (
    <div role={tone === "danger" ? "alert" : "note"} className={cn("flex items-start gap-2 rounded-lg border p-3 text-sm", TONES[tone], className)}>
      <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="min-w-0">
        {title ? <p className="font-semibold">{title}</p> : null}
        <div>{children}</div>
      </div>
    </div>
  );
}

/**
 * A control the backend cannot serve yet. It stays visible and focusable (aria-disabled), never
 * pretends to work, and always carries its reason as visible text.
 */
export function NotSupported({ label, reason, id, className }: { label: string; reason: string; id: string; className?: string }) {
  return (
    <div className={cn("flex flex-col items-start gap-1.5", className)}>
      <Button variant="outline" className="h-auto max-w-full flex-wrap justify-start whitespace-normal py-2 text-left" aria-disabled="true" aria-describedby={`${id}-why`} onClick={(e) => e.preventDefault()}>
        <Ban aria-hidden /> {label}
        <Badge variant="warning" className="ml-1">
          Not yet supported
        </Badge>
      </Button>
      <p id={`${id}-why`} className="max-w-xl text-xs text-muted-foreground">
        {reason}
      </p>
    </div>
  );
}

export function Stat({ label, value, hint, className }: { label: string; value: ReactNode; hint?: ReactNode; className?: string }) {
  return (
    <div className={cn("min-w-0 rounded-lg border bg-card px-4 py-3", className)}>
      <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="mt-1">
        <span className="block truncate text-xl font-semibold tabular">{value}</span>
        {hint ? <span className="mt-0.5 block text-xs text-muted-foreground">{hint}</span> : null}
      </dd>
    </div>
  );
}

export function InlineLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="font-medium text-primary underline underline-offset-4">
      {children}
    </Link>
  );
}

/** Standard loading / error / data switch for a TanStack query result. */
export function QueryBoundary<T>({
  query,
  children,
  loadingLabel,
  rows,
  missing,
}: {
  query: { data: T | undefined; isPending: boolean; isError: boolean; error: unknown; refetch: () => unknown };
  children: (data: T) => ReactNode;
  loadingLabel?: string;
  rows?: number;
  /** Rendered (as a "Not yet supported" control) when the backend does not have the endpoint at all. */
  missing?: { id: string; label: string; reason: string };
}) {
  if (query.isPending) return <LoadingState label={loadingLabel} rows={rows} />;
  if (query.isError && missing && isMissingEndpoint(query.error)) return <NotSupported {...missing} />;
  if (query.isError) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  return <>{children(query.data as T)}</>;
}

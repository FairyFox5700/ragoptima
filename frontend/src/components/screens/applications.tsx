"use client";

import { RefreshCw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Callout, NotSupported, PageHeader, QueryBoundary, Stat } from "@/components/state";
import { useCapabilities, useHealth, useParameters } from "@/lib/api/hooks";
import { API_URL } from "@/lib/config";

function BadgeList({ items, empty, variant = "neutral" }: { items: readonly string[]; empty: string; variant?: "neutral" | "primary" | "warning" }) {
  if (items.length === 0) return <p className="text-sm text-muted-foreground">{empty}</p>;
  return (
    <ul className="flex flex-wrap gap-1.5">
      {items.map((i) => (
        <li key={i}>
          <Badge variant={variant} className="font-mono">
            {i}
          </Badge>
        </li>
      ))}
    </ul>
  );
}

export function ApplicationsScreen() {
  const health = useHealth();
  const caps = useCapabilities();
  const params = useParameters();

  return (
    <>
      <PageHeader
        title="Applications"
        description="The RAG application connected to this backend and the parameters the optimizer is allowed to change on it."
        actions={
          <Button
            variant="outline"
            onClick={() => {
              void health.refetch();
              void caps.refetch();
            }}
          >
            <RefreshCw aria-hidden /> Test connection
          </Button>
        }
      />

      <div className="grid gap-6">
        <Card>
          <CardHeader>
            <CardTitle>Registered application</CardTitle>
            <CardDescription>This backend milestone serves exactly one application, wired at server start.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <QueryBoundary query={health} loadingLabel="Checking application">
              {(h) => (
                <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
                  <Stat label="Adapter health" value={h.adapter.healthy ? "Healthy" : "Unhealthy"} hint={h.adapter.detail} />
                  <Stat label="Mode" value={h.adapter.simulated ? "Simulated" : "Live"} hint={h.adapter.simulated ? "Synthetic legal RAG; no real LLM or vector DB" : "Measured on a live system"} />
                  <Stat label="Backend version" value={`v${h.version}`} hint={`database ${h.database}`} />
                  <Stat label="API base URL" value={<span className="font-mono text-base">{API_URL}</span>} hint="NEXT_PUBLIC_API_URL" />
                </dl>
              )}
            </QueryBoundary>
            <NotSupported
              id="register-app"
              label="Register another application"
              reason="The backend now serves POST /api/applications (black-box HTTP; LangChain/LlamaIndex via operator-registered factories), but this screen is not wired to it yet. Use the API; see docs/CONNECTORS.md."
            />
          </CardContent>
        </Card>

        <QueryBoundary query={caps} loadingLabel="Loading capabilities">
          {(c) => (
            <>
              <Card>
                <CardHeader>
                  <CardTitle>Tunable parameters</CardTitle>
                  <CardDescription>
                    {c.supported_parameters.length} supported · {c.unsupported_parameters.length} declared but unsupported (never tested by the optimizer).
                  </CardDescription>
                </CardHeader>
                <CardContent className="flex flex-col gap-5">
                  <section aria-labelledby="supported-h">
                    <h3 id="supported-h" className="mb-2 text-sm font-semibold">
                      Supported
                    </h3>
                    <BadgeList items={c.supported_parameters} empty="None." variant="primary" />
                  </section>
                  <section aria-labelledby="reindex-h">
                    <h3 id="reindex-h" className="mb-2 text-sm font-semibold">
                      Require re-indexing when changed
                    </h3>
                    <BadgeList items={c.requires_reindex} empty="None." />
                  </section>
                  <details>
                    <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary underline underline-offset-4">
                      Unsupported parameters ({c.unsupported_parameters.length})
                    </summary>
                    <div className="mt-2">
                      <BadgeList items={c.unsupported_parameters} empty="None." variant="warning" />
                    </div>
                  </details>
                </CardContent>
              </Card>

              <Card>
                <CardHeader>
                  <CardTitle>Providers and methods</CardTitle>
                </CardHeader>
                <CardContent className="grid gap-5 md:grid-cols-2">
                  <div>
                    <h3 className="mb-2 text-sm font-semibold">Retrieval methods</h3>
                    <BadgeList items={c.retrieval_methods} empty="None declared." />
                  </div>
                  <div>
                    <h3 className="mb-2 text-sm font-semibold">Embedding providers</h3>
                    <BadgeList items={c.embedding_providers} empty="None declared." />
                  </div>
                  <div>
                    <h3 className="mb-2 text-sm font-semibold">Generation providers</h3>
                    <BadgeList items={c.generation_providers} empty="None declared." />
                  </div>
                  <div>
                    <h3 className="mb-2 text-sm font-semibold">Per-request parameters</h3>
                    <BadgeList items={c.per_request} empty="None declared." />
                  </div>
                  <div>
                    <h3 className="mb-2 text-sm font-semibold">Need an infrastructure change</h3>
                    <BadgeList items={c.requires_infrastructure_change} empty="None declared." />
                  </div>
                </CardContent>
              </Card>
            </>
          )}
        </QueryBoundary>

        {params.data && caps.data ? (
          <Callout title="Registry vs. application">
            The registry defines {params.data.length} parameters; the application supports {caps.data.supported_parameters.filter((p) => params.data.some((d) => d.id === p)).length} of them. The Configuration Studio and Experiment Builder only offer registry parameters.
          </Callout>
        ) : null}
      </div>
    </>
  );
}

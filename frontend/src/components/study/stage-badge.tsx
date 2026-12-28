import { Badge } from "@/components/ui/badge";
import type { StageState } from "@/lib/protocol";

const STATE_LABEL: Record<StageState, string> = { done: "Done", active: "Running", pending: "Pending", skipped: "Skipped", manual: "Manual step" };
const STATE_VARIANT: Record<StageState, "success" | "primary" | "neutral" | "warning" | "outline"> = {
  done: "success",
  active: "primary",
  pending: "neutral",
  skipped: "warning",
  manual: "outline",
};

export function StageBadge({ state }: { state: StageState }) {
  return <Badge variant={STATE_VARIANT[state]}>{STATE_LABEL[state]}</Badge>;
}

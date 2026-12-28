"use client";

import { Background, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useMemo } from "react";
import type { Stage } from "@/lib/protocol";
import { StageBadge } from "./stage-badge";

type StageNode = Node<{ stage: Stage; index: number }, "stage">;

function StageNodeView({ data }: NodeProps<StageNode>) {
  return (
    <div className="w-[200px] rounded-lg border bg-card px-3 py-2 text-left shadow-sm">
      <Handle type="target" position={Position.Left} isConnectable={false} className="!bg-muted-foreground" />
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-semibold">
          {data.index + 1}. {data.stage.label}
        </span>
      </div>
      <p className="mt-0.5 text-xs text-muted-foreground">{data.stage.detail}</p>
      <div className="mt-1.5">
        <StageBadge state={data.stage.state} />
      </div>
      <Handle type="source" position={Position.Right} isConnectable={false} className="!bg-muted-foreground" />
    </div>
  );
}

const nodeTypes = { stage: StageNodeView };

export default function ProtocolFlowCanvas({ stages }: { stages: Stage[] }) {
  const nodes = useMemo<StageNode[]>(
    () =>
      stages.map((stage, index) => ({
        id: stage.id,
        type: "stage",
        position: { x: (index % 3) * 270, y: Math.floor(index / 3) * 130 },
        data: { stage, index },
        draggable: false,
        connectable: false,
      })),
    [stages],
  );
  const edges = useMemo<Edge[]>(
    () =>
      stages.slice(1).map((s, i) => ({
        id: `${stages[i]!.id}->${s.id}`,
        source: stages[i]!.id,
        target: s.id,
        type: "smoothstep",
        animated: s.state === "active",
        markerEnd: { type: MarkerType.ArrowClosed },
      })),
    [stages],
  );
  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      fitView
      fitViewOptions={{ padding: 0.12 }}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable={false}
      zoomOnScroll={false}
      zoomOnPinch={false}
      zoomOnDoubleClick={false}
      panOnDrag={false}
      preventScrolling={false}
      proOptions={{ hideAttribution: false }}
      aria-label="Optimization protocol diagram"
    >
      <Background gap={20} />
    </ReactFlow>
  );
}

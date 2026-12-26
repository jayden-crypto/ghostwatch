import type { Metadata } from "next";
import { Suspense } from "react";

import { AgentRoute } from "@/components/agents/agent-view";
import { PageSkeleton } from "@/components/data/states";

export const metadata: Metadata = { title: "Agent" };

export default function AgentPage() {
  // The id is read in the browser (see AgentRoute).
  return (
    <Suspense fallback={<div data-page-loading="" className="contents"><PageSkeleton label="Loading agent" /></div>}>
      <AgentRoute />
    </Suspense>
  );
}

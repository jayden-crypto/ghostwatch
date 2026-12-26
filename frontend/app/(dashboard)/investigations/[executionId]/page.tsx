import type { Metadata } from "next";
import { Suspense } from "react";

import { InvestigationRoute } from "@/components/investigation/investigation-view";
import { PageSkeleton } from "@/components/data/states";

export const metadata: Metadata = { title: "Investigation" };

export default function InvestigationPage() {
  // The id is read in the browser (see InvestigationRoute).
  return (
    <Suspense fallback={<div data-page-loading="" className="contents"><PageSkeleton label="Loading investigation" /></div>}>
      <InvestigationRoute />
    </Suspense>
  );
}

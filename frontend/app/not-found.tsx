import { SearchX } from "lucide-react";
import Link from "next/link";

import { EmptyState } from "@/components/data/empty-state";
import { AppShell } from "@/components/shell/app-shell";
import { Page } from "@/components/shell/page";
import { Button } from "@/components/ui/button";

/** Unknown dashboard paths. The share-only server never gets here: it answers 404 for them itself. */
export default function NotFound() {
  return (
    <AppShell>
      <Page title="Page not found">
        <EmptyState
          icon={SearchX}
          title="There is nothing at this address"
          description="The link may be wrong, or the page may have moved."
          action={
            <Button asChild variant="outline" size="sm">
              <Link href="/">Go to the overview</Link>
            </Button>
          }
        />
      </Page>
    </AppShell>
  );
}

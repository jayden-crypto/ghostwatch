import type { Metadata } from "next";

import { ConnectView } from "@/components/connect/connect-view";

export const metadata: Metadata = { title: "Connect an agent" };

export default function ConnectPage() {
  return <ConnectView />;
}

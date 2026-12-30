import type { Metadata } from "next";
import { Suspense } from "react";

import { ControlRoomView } from "@/components/control-room/control-room-view";

export const metadata: Metadata = { title: "Control room" };

export default function ControlRoomPage() {
  // What to show lives in the query string, which is only known per request.
  return (
    <Suspense>
      <ControlRoomView />
    </Suspense>
  );
}

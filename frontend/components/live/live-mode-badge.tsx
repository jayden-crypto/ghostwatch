import { API_MODE } from "@/lib/api/config";

/**
 * MOCK DATA on the share page in mock mode, so fixture data is never mistaken for a real run.
 * In live mode it shows nothing: the dashboard's badge names the main API, which this page never talks to.
 */
export function LiveModeBadge() {
  if (API_MODE !== "mock") return null;
  return (
    <span
      data-testid="mode-badge"
      title="Everything on screen comes from contract fixtures, not from a backend."
      className="rounded-sm border border-timed-out/50 px-1.5 py-0.5 font-mono text-[11px] font-medium tracking-wider text-timed-out"
    >
      MOCK DATA
    </span>
  );
}

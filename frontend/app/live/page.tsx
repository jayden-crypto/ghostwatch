import { LiveEntry } from "@/components/live/live-entry";

/** `/live#t=<token>`: join a shared run. Everything happens in the browser, which alone sees the fragment. */
export default function LivePage() {
  return <LiveEntry />;
}

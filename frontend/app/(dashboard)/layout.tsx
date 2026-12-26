import { AppShell } from "@/components/shell/app-shell";

/** The dashboard's frame: sidebar, breadcrumbs, mode badge. The share page (`/live`) has its own. */
export default function DashboardLayout({ children }: LayoutProps<"/">) {
  return <AppShell>{children}</AppShell>;
}

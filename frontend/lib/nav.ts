import {
  Activity,
  Blocks,
  FileSearch,
  History,
  LayoutDashboard,
  ListTree,
  Plug,
  Rows2,
  Settings,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
}

/** The design of 2026-12-28 has these two. They stand above the sections of the plan, which keep their places. */
export const LIVE_ITEMS: NavItem[] = [
  { href: "/control-room", label: "Control room", icon: Rows2 },
  { href: "/connect", label: "Connect an agent", icon: Plug },
];

/** The eight sections of PROJECT_PLAN §6, in the order of the product spec. */
const SECTIONS: NavItem[] = [
  { href: "/", label: "Overview", icon: LayoutDashboard },
  { href: "/agents", label: "Agents", icon: Blocks },
  { href: "/executions", label: "Executions", icon: Activity },
  { href: "/traces", label: "Traces", icon: ListTree },
  { href: "/anomalies", label: "Anomalies", icon: TriangleAlert },
  { href: "/investigations", label: "Investigations", icon: FileSearch },
  { href: "/replays", label: "Replays", icon: History },
  { href: "/settings", label: "Settings", icon: Settings },
];

export const NAV_ITEMS: NavItem[] = [...LIVE_ITEMS, ...SECTIONS];

export const isActive = (href: string, pathname: string): boolean =>
  href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);

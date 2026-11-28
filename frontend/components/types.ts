export const sections = [
  "Overview",
  "Discovery",
  "Matches",
  "Resume",
  "Review",
  "Tracker",
  "Analytics",
  "Settings",
] as const;
export type Section = (typeof sections)[number];
export const icons = ["◫", "⌕", "◇", "▤", "☑", "▦", "▥", "⚙"];

export type Shared = {
  epoch: number;
  busy: boolean;
  action: (work: () => Promise<unknown>, message?: string) => Promise<void>;
};

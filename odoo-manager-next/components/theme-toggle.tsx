"use client";

import { SegmentedControl } from "@radix-ui/themes";
import { useTheme } from "next-themes";

export function ThemeToggle() {
  const { theme, setTheme } = useTheme();

  return (
    <SegmentedControl.Root aria-label="Thème" value={theme ?? "system"} onValueChange={setTheme}>
      <SegmentedControl.Item value="light">Clair</SegmentedControl.Item>
      <SegmentedControl.Item value="dark">Sombre</SegmentedControl.Item>
      <SegmentedControl.Item value="system">Comme le système</SegmentedControl.Item>
    </SegmentedControl.Root>
  );
}

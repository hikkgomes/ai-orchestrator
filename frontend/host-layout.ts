/** Apply only insets reported by the MCP host. The desktop host includes its
 * floating composer reserve; a collapsed composer can report a smaller inset. */
export function applyHostLayout(context: { safeAreaInsets?: { top?: number; right?: number; bottom?: number; left?: number } }, root: HTMLElement = document.documentElement) {
  if (!context.safeAreaInsets) return;
  for (const edge of ["top", "right", "bottom", "left"] as const) {
    const value = context.safeAreaInsets[edge];
    if (typeof value === "number" && Number.isFinite(value) && value >= 0) root.style.setProperty(`--host-${edge}`, `${value}px`);
  }
}

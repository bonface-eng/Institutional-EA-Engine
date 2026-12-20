import React from "react";
import { Moon, Sun } from "lucide-react";
import { useTheme } from "../context/ThemeContext";

export const ThemeToggleButton: React.FC<{
  variant?: "header" | "pill" | "mobile";
}> = ({ variant = "header" }) => {
  const { theme, toggleTheme } = useTheme();
  const label = theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
  const className = variant === "pill"
    ? "iea-pill-control px-3 py-1.5 font-semibold inline-flex items-center gap-1.5 text-iea-textPrimary"
    : variant === "mobile"
      ? "flex h-full w-full flex-col items-center justify-center gap-1 text-[11px] font-medium text-iea-textSecondary"
      : "iea-header-icon-btn";

  return (
    <button type="button" onClick={toggleTheme} aria-label={label} title={label} className={className}>
      {theme === "dark" ? <Sun className="h-4 w-4" aria-hidden="true" /> : <Moon className="h-4 w-4" aria-hidden="true" />}
      {variant === "mobile" && <span>Theme</span>}
      {variant === "pill" && <span>{theme === "dark" ? "Dark" : "Light"}</span>}
    </button>
  );
};

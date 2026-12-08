import { Moon, Sun } from 'lucide-react';
import { useTheme } from 'next-themes';
import { otherTheme } from '@/lib/theme';

export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();
  const next = otherTheme(resolvedTheme);
  const label = next === 'dark' ? 'Switch to dark theme' : 'Switch to light theme';
  return (
    <button type="button" className="theme-toggle" aria-label={label} title={label} onClick={() => setTheme(next)}>
      {next === 'dark' ? <Moon className="size-4" aria-hidden="true" /> : <Sun className="size-4" aria-hidden="true" />}
    </button>
  );
}

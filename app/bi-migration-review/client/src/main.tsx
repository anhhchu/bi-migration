import { ResourceStatusIndicator, ResourceStatusProvider } from '@databricks/appkit-ui/react';
import { ThemeProvider } from 'next-themes';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import App from './App.tsx';
import { ErrorBoundary } from './ErrorBoundary.tsx';
import { THEME_STORAGE_KEY } from './lib/theme.ts';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {/*
     * Opens light, whatever the OS appearance, until the user picks dark with the
     * header toggle; the choice is saved. index.html applies it before first paint.
     */}
    <ThemeProvider
      attribute="class"
      defaultTheme="light"
      enableSystem={false}
      storageKey={THEME_STORAGE_KEY}
      disableTransitionOnChange
    >
      <ErrorBoundary>
        {/*
         * Surfaces resource readiness (e.g. SQL warehouse cold-starts) as a
         * single sonner toast across the whole tree. Both are no-ops when
         * nothing's pending; remove them to render the aggregate yourself
         * via useResourceStatus(). Apps that already mount their own
         * <Toaster /> can swap the indicator for useResourceStatusToaster().
         */}
        <ResourceStatusProvider>
          <ResourceStatusIndicator />
          <App />
        </ResourceStatusProvider>
      </ErrorBoundary>
    </ThemeProvider>
  </StrictMode>
);

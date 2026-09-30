import { useEffect } from 'react';

/** Sets the browser tab title to "<page> · Learning OS" while the page is mounted. */
export function usePageTitle(page: string): void {
  useEffect(() => {
    const previous = document.title;
    document.title = `${page} · Learning OS`;
    return () => {
      document.title = previous;
    };
  }, [page]);
}

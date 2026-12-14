import { useEffect, useState } from 'react';

/**
 * The current moment, re-read every `intervalMs` (15 s by default), so what a
 * component works out from the clock -- a chapter exam's Join opening from 5
 * minutes before it, say -- changes while the page stays open. It reads
 * nothing from the API.
 */
export function useNow(intervalMs = 15000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}

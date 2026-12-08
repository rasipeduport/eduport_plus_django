import { useEffect, useState } from 'react';

/**
 * The current moment (ms), re-read just as each minute begins -- so a time offered by the session scheduling pickers
 * (lib/future-slots) stops being offered the moment it is no longer strictly later than now, not up to a polling
 * interval afterwards. Every zone's minutes start together, so one timer serves them all.
 */
export function useMinuteClock() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    let timer;
    const next = () => {
      timer = setTimeout(() => {
        setNow(Date.now());
        next();
      }, 60_000 - (Date.now() % 60_000) + 25);
    };
    next();
    return () => clearTimeout(timer);
  }, []);
  return now;
}

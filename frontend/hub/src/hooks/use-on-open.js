import { useState } from 'react';

/** Reset a dialog's state (`reset`) each time it opens, not on every render. */
export function useOnOpen(open, reset) {
  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) reset();
  }
}

import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Info } from 'lucide-react';
import { cn } from '../../lib/utils';

const GAP = 8; // between the icon and the bubble
const EDGE = 12; // the bubble keeps this far from the screen edges
const HOVER_CLOSE_MS = 120; // lets the pointer cross the gap onto the bubble

/**
 * A small (i) that explains a score. With a mouse it opens on hover (and the
 * bubble itself can be hovered); a tap, click, Enter or Space pins it open;
 * Escape, a tap or click outside, scrolling or resizing closes it. Keyboard
 * focus shows it too. The bubble sits in a portal with fixed positioning,
 * under the icon (above when there is no room) and inside the screen, so no
 * card clips it.
 */
export function InfoTip({ label, children, className }) {
  const id = useId();
  const buttonRef = useRef(null);
  const bubbleRef = useRef(null);
  const closeTimer = useRef(null);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [position, setPosition] = useState(null);
  const open = hovered || focused || pinned;

  const hoverOn = (e) => {
    if (e.pointerType !== 'mouse') return;
    clearTimeout(closeTimer.current);
    setHovered(true);
  };
  const hoverOff = (e) => {
    if (e.pointerType !== 'mouse') return;
    clearTimeout(closeTimer.current);
    closeTimer.current = setTimeout(() => setHovered(false), HOVER_CLOSE_MS);
  };

  useLayoutEffect(() => {
    if (!open) {
      setPosition(null);
      return;
    }
    const button = buttonRef.current;
    const bubble = bubbleRef.current;
    if (!button || !bubble) return;
    const r = button.getBoundingClientRect();
    const width = bubble.offsetWidth;
    const height = bubble.offsetHeight;
    const left = Math.min(Math.max(r.left + r.width / 2 - width / 2, EDGE), window.innerWidth - width - EDGE);
    const below = r.bottom + GAP;
    const fitsBelow = below + height <= window.innerHeight - EDGE;
    const top = fitsBelow || r.top - GAP - height < EDGE ? below : r.top - GAP - height;
    setPosition({ top, left });
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const close = () => {
      clearTimeout(closeTimer.current);
      setHovered(false);
      setFocused(false);
      setPinned(false);
    };
    const onKeyDown = (e) => {
      if (e.key === 'Escape') close();
    };
    const onPointerDown = (e) => {
      if (buttonRef.current?.contains(e.target) || bubbleRef.current?.contains(e.target)) return;
      close();
    };
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('pointerdown', onPointerDown);
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
    };
  }, [open]);

  useEffect(() => () => clearTimeout(closeTimer.current), []);

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-describedby={open ? id : undefined}
        onClick={() => setPinned((v) => !v)}
        onPointerEnter={hoverOn}
        onPointerLeave={hoverOff}
        onFocus={(e) => {
          // Keyboard focus only: a tap focuses the button too, and the tap already pins it.
          try {
            if (e.currentTarget.matches(':focus-visible')) setFocused(true);
          } catch {
            /* :focus-visible unsupported */
          }
        }}
        onBlur={() => setFocused(false)}
        className={cn(
          // A 20px icon with a 44px tap area (the ::before), no layout change.
          'text-text-muted hover:text-text-secondary relative inline-flex h-5 w-5 shrink-0 cursor-pointer items-center justify-center rounded-full transition-colors',
          "before:absolute before:-inset-3 before:content-['']",
          'focus-visible:ring-primary/40 focus-visible:ring-2 focus-visible:outline-none',
          open && 'text-text-secondary',
          className
        )}
      >
        <Info className="h-3.5 w-3.5" aria-hidden="true" />
      </button>
      {open &&
        createPortal(
          <div
            ref={bubbleRef}
            id={id}
            role="tooltip"
            onPointerEnter={hoverOn}
            onPointerLeave={hoverOff}
            style={{ position: 'fixed', top: position?.top ?? 0, left: position?.left ?? 0, visibility: position ? 'visible' : 'hidden' }}
            className="border-border bg-surface-elevated text-text-secondary z-50 w-64 max-w-[calc(100vw-24px)] rounded-xl border px-3 py-2 text-xs leading-relaxed shadow-md"
          >
            {children}
          </div>,
          document.body
        )}
    </>
  );
}

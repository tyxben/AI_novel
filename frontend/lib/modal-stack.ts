"use client";

import { useEffect, useRef } from "react";

/* ------------------------------------------------------------------ */
/*  Reference-counted body scroll lock                                */
/* ------------------------------------------------------------------ */

let lockCount = 0;
let savedBodyOverflow: string | null = null;

/**
 * Locks `document.body.style.overflow` while `active` is true using a
 * module-level reference count so nested drawers/modals never restore
 * scroll prematurely or overwrite the original overflow value.
 */
export function useBodyScrollLock(active: boolean): void {
  useEffect(() => {
    if (!active || typeof document === "undefined") return;

    if (lockCount === 0) {
      savedBodyOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";
    }
    lockCount += 1;

    let released = false;
    return () => {
      if (released) return;
      released = true;
      lockCount = Math.max(0, lockCount - 1);
      if (lockCount === 0) {
        document.body.style.overflow = savedBodyOverflow ?? "";
        savedBodyOverflow = null;
      }
    };
  }, [active]);
}

/* ------------------------------------------------------------------ */
/*  Single-listener topmost-modal Escape stack                        */
/* ------------------------------------------------------------------ */

interface EscapeStackEntry {
  id: number;
  handlerRef: { current: () => void };
}

const escapeStack: EscapeStackEntry[] = [];
let nextModalId = 0;
let escapeListenerAttached = false;

function handleGlobalEscapeKeyDown(e: KeyboardEvent): void {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  const top = escapeStack[escapeStack.length - 1];
  if (!top) return;
  top.handlerRef.current();
}

function attachEscapeListener(): void {
  if (escapeListenerAttached || typeof window === "undefined") return;
  window.addEventListener("keydown", handleGlobalEscapeKeyDown);
  escapeListenerAttached = true;
}

function detachEscapeListenerIfEmpty(): void {
  if (
    !escapeListenerAttached ||
    escapeStack.length > 0 ||
    typeof window === "undefined"
  ) {
    return;
  }
  window.removeEventListener("keydown", handleGlobalEscapeKeyDown);
  escapeListenerAttached = false;
}

/**
 * Registers an open modal/drawer on a shared LIFO stack backed by a single
 * window `keydown` listener so pressing `Escape` only invokes the topmost
 * active modal's handler. Always reads the latest `onEscape` via a ref.
 */
export function useTopModalEscape(
  active: boolean,
  onEscape: () => void
): void {
  const handlerRef = useRef(onEscape);
  handlerRef.current = onEscape;

  useEffect(() => {
    if (!active || typeof window === "undefined") return;

    const id = ++nextModalId;
    escapeStack.push({ id, handlerRef });
    attachEscapeListener();

    return () => {
      const idx = escapeStack.findIndex((entry) => entry.id === id);
      if (idx !== -1) {
        escapeStack.splice(idx, 1);
      }
      detachEscapeListenerIfEmpty();
    };
  }, [active]);
}

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

/**
 * Typewriter buffer: smooth out uneven token arrival (plan §2.5).
 *
 * `enqueue` / `reset` / `flush` are stable (useCallback + memoized controls).
 * `displayed` updates independently and must not be wired into WS effect deps.
 */
export function useTypewriter(charsPerFrame = 2) {
  const [displayed, setDisplayed] = useState("");
  const queueRef = useRef("");
  const shownRef = useRef("");
  const rafRef = useRef<number | null>(null);
  const reducedRef = useRef(false);

  useEffect(() => {
    reducedRef.current =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }, []);

  const pump = useCallback(() => {
    if (!queueRef.current) {
      rafRef.current = null;
      return;
    }
    const take = reducedRef.current ? queueRef.current.length : Math.max(1, charsPerFrame);
    const chunk = queueRef.current.slice(0, take);
    queueRef.current = queueRef.current.slice(take);
    shownRef.current += chunk;
    setDisplayed(shownRef.current);
    rafRef.current = requestAnimationFrame(pump);
  }, [charsPerFrame]);

  const enqueue = useCallback(
    (text: string) => {
      if (!text) return;
      if (reducedRef.current) {
        shownRef.current += text;
        setDisplayed(shownRef.current);
        return;
      }
      queueRef.current += text;
      if (rafRef.current == null) {
        rafRef.current = requestAnimationFrame(pump);
      }
    },
    [pump],
  );

  const reset = useCallback((seed = "") => {
    queueRef.current = "";
    shownRef.current = seed;
    setDisplayed(seed);
    if (rafRef.current != null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const flush = useCallback(() => {
    if (queueRef.current) {
      shownRef.current += queueRef.current;
      queueRef.current = "";
      setDisplayed(shownRef.current);
    }
    if (rafRef.current != null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  useEffect(
    () => () => {
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    },
    [],
  );

  const controls = useMemo(
    () => ({ enqueue, reset, flush }),
    [enqueue, reset, flush],
  );

  return { displayed, ...controls };
}

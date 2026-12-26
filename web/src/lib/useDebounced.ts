import { useEffect, useState } from "react";

/** ``value`` once it has stayed the same for ``ms``. An empty value counts at once. */
export function useDebounced(value: string, ms: number): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), value ? ms : 0);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return value ? settled : "";
}

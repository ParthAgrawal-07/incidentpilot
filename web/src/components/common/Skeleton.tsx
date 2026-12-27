/** Grey bars in the place of text that is on its way. Screen readers get the page's own words. */
export function Skeleton({ lines = 1, className = "" }: { lines?: number; className?: string }) {
  return (
    <span className={`skeleton ${className}`} aria-hidden="true">
      {Array.from({ length: lines }, (_, i) => (
        <span key={i} />
      ))}
    </span>
  );
}

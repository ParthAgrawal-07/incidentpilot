import shots from "@/data/shots.json";

interface ShotProps {
  /** A screenshot in public/shots. tools/site_shots.py takes them and writes their sizes. */
  name: keyof typeof shots;
  alt: string;
  className?: string;
  eager?: boolean;
}

/** A product screenshot, with its own capture for phones so it stays readable. */
export function Shot({ name, alt, className, eager = false }: ShotProps) {
  const { wide, phone } = shots[name];
  return (
    <picture className={className}>
      <source media="(max-width: 40rem)" srcSet={`/shots/${name}-phone.webp`} {...phone} />
      <img
        className="shot"
        src={`/shots/${name}.webp`}
        {...wide}
        alt={alt}
        loading={eager ? "eager" : "lazy"}
        fetchPriority={eager ? "high" : "auto"}
      />
    </picture>
  );
}

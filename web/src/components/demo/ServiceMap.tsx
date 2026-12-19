import type { Stage } from "@/lib/types";

const NODES = [
  { name: "gateway", x: 10, y: 100, width: 130 },
  { name: "orders", x: 210, y: 100, width: 130 },
  { name: "inventory", x: 410, y: 30, width: 140 },
  { name: "payments", x: 410, y: 170, width: 140 },
] as const;

interface ServiceMapProps {
  /** The service the picked failure is about. */
  picked: string;
  stage: Stage | null;
}

export function ServiceMap({ picked, stage }: ServiceMapProps) {
  const broken = stage === "breaking" || stage === "investigating";
  return (
    <svg
      className={stage ? "map busy" : "map"}
      viewBox="0 0 560 260"
      role="img"
      aria-label={`The shop: the gateway calls orders, and orders calls inventory and payments.${
        broken ? ` ${picked} is broken.` : ""
      }`}
    >
      <path d="M140 130H210" />
      <path d="M340 130C380 130 370 60 410 60" />
      <path d="M340 130C380 130 370 200 410 200" />
      {NODES.map(({ name, x, y, width }) => (
        <g
          key={name}
          data-service={name}
          className={name === picked ? (broken ? "node broken" : "node picked") : "node"}
        >
          <rect x={x} y={y} width={width} height="60" rx="10" />
          <text x={x + width / 2} y={y + 37}>
            {name}
          </text>
        </g>
      ))}
    </svg>
  );
}

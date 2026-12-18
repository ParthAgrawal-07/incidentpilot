"""Grow the 10 base scenarios into a labelled benchmark of 50+ (IP-19, ADR-0021).

Every variant comes from a template: one fault family (error rate, latency, slow query, memory
leak, dependency timeout, bad config, service down) applied to a service at an intensity. A
seeded random generator then picks each variant's timing (how long traffic runs before the
fault) and whether a mild *noise* fault runs on another service at the same time. Noise faults
stay under every alert threshold, so the labelled root cause is still the only one.

The output is written to ``benchmark/scenarios.yaml`` and committed, so a reviewer can read
every scenario, and a test checks the file still equals what this script makes.

    python -m benchmark.generate           # rewrite benchmark/scenarios.yaml
    python -m benchmark.generate --check   # exit 1 if the file is out of date
"""

from __future__ import annotations

import argparse
import random
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yaml

from benchmark.catalog import (
    BENCHMARK_PATH,
    CATALOG_PATH,
    Catalog,
    Category,
    CodeChangeStep,
    DemoService,
    ExpectedAlert,
    FaultStep,
    RootCause,
    Scenario,
    Step,
    StopServiceStep,
    load_catalog,
)
from demo.common.faults import FaultType

SEED = 20260118
WARMUPS_S = (20.0, 45.0, 90.0)
NOISE_SHARE = 0.4
"""Share of variants that get a noise fault on another service."""

SERVICES: tuple[DemoService, ...] = ("gateway", "orders", "payments", "inventory")
QUERYING: tuple[DemoService, ...] = ("orders", "payments", "inventory")
"""Services that run (simulated) database queries; the gateway runs none."""
CALLS: tuple[tuple[DemoService, DemoService], ...] = (
    ("gateway", "orders"),
    ("orders", "inventory"),
    ("orders", "payments"),
)
"""(caller, callee) pairs in the demo."""
BAD_CONFIGS: tuple[tuple[DemoService, str, str], ...] = (
    ("payments", "fee_percent", "12"),
    ("payments", "fee_percent", "abc"),
    ("orders", "unit_price", "n/a"),
    ("orders", "unit_price", "nine"),
)

NOISE: tuple[tuple[FaultType, dict[str, float | str]], ...] = (
    (FaultType.LATENCY, {"ms": 80.0}),
    (FaultType.ERROR_RATE, {"rate": 0.01}),
)
"""Mild faults: under the 500 ms p95 and 5% error alert thresholds even with traffic."""


@dataclass(frozen=True)
class Variant:
    """One templated scenario before timing and noise are chosen."""

    family: str
    slug: str
    title: str
    step: Step
    alert: ExpectedAlert
    cause: RootCause


def _cause(
    service: DemoService,
    category: Category,
    explanation: str,
    also: tuple[DemoService, ...] = (),
) -> RootCause:
    return RootCause(
        service=service,
        acceptable_services=list(also),
        category=category,
        explanation=explanation,
    )


def _fault(service: DemoService, kind: FaultType, **params: float | str) -> FaultStep:
    return FaultStep(kind="fault", service=service, type=kind, params=params)


def variants() -> Iterator[Variant]:
    """Every templated variant, in a fixed order."""
    for service in SERVICES:
        for rate in (0.15, 0.3, 0.6):
            pct = round(rate * 100)
            yield Variant(
                "error-rate",
                f"{service}-r{pct}",
                f"{service} fails {pct}% of requests",
                _fault(service, FaultType.ERROR_RATE, rate=rate),
                ExpectedAlert(alertname="HighErrorRate", service=service),
                _cause(
                    service,
                    Category.APPLICATION,
                    f"{service} returns 500 on about {pct}% of requests with unhandled errors "
                    "in its logs; its callers fail only because it did.",
                ),
            )
    for service in SERVICES:
        for ms in (700, 1500):
            yield Variant(
                "latency",
                f"{service}-{ms}ms",
                f"{service} adds {ms} ms to every request",
                _fault(service, FaultType.LATENCY, ms=float(ms)),
                ExpectedAlert(alertname="HighLatency", service=service),
                _cause(
                    service,
                    Category.APPLICATION,
                    f"Every {service} request takes about {ms} ms longer with no slow query "
                    "or dependency behind it; callers are slow because they wait on it.",
                ),
            )
    for service in QUERYING:
        for ms in (800, 2000):
            yield Variant(
                "slow-query",
                f"{service}-{ms}ms",
                f"{service} database queries take {ms} ms longer",
                _fault(service, FaultType.SLOW_QUERY, ms=float(ms)),
                ExpectedAlert(alertname="HighLatency", service=service),
                _cause(
                    service,
                    Category.DATABASE,
                    f"Database queries in {service} take about {ms} ms longer, so its "
                    "requests are slow; the query duration metrics show where the time goes.",
                ),
            )
    for service in SERVICES:
        for mb in (0.2, 0.4):
            yield Variant(
                "memory-leak",
                f"{service}-{round(mb * 10)}",
                f"{service} leaks {mb} MB per request",
                _fault(service, FaultType.MEMORY_LEAK, mb_per_request=mb),
                ExpectedAlert(alertname="MemoryGrowth", service=service),
                _cause(
                    service,
                    Category.RESOURCE,
                    f"{service} keeps about {mb} MB per request, so its resident memory grows "
                    "steadily toward the container limit.",
                ),
            )
    for caller, callee in CALLS:
        yield Variant(
            "dependency-timeout",
            f"{caller}-to-{callee}",
            f"Calls from {caller} to {callee} time out",
            _fault(caller, FaultType.DEPENDENCY_TIMEOUT, target=callee),
            ExpectedAlert(alertname="HighErrorRate", service=caller),
            _cause(
                caller,
                Category.NETWORK,
                f"{caller}'s calls to {callee} time out, so {caller} returns 504; {callee} "
                f"itself looks healthy in its own metrics.",
                also=(callee,),
            ),
        )
    for service, key, value in BAD_CONFIGS:
        yield Variant(
            "bad-config",
            f"{service}-{key.replace('_', '-')}-{_slug(value)}",
            f"{service} deployed with {key} = {value!r}",
            _fault(service, FaultType.BAD_CONFIG, key=key, value=value),
            ExpectedAlert(alertname="HighErrorRate", service=service),
            _cause(
                service,
                Category.CONFIG,
                f"{service} reads {key} = {value!r}, which it cannot use, so its requests "
                "fail with a configuration error in the logs.",
            ),
        )
    for service in ("orders", "payments", "inventory"):
        yield Variant(
            "service-down",
            service,
            f"{service} container stopped",
            StopServiceStep(kind="stop_service", service=service),
            ExpectedAlert(alertname="ServiceDown", service=service),
            _cause(
                service,
                Category.AVAILABILITY,
                f"The {service} container is stopped; Prometheus cannot scrape it and its "
                "callers fail to connect.",
            ),
        )


HARD_KINDS = ("two-faults", "misleading-deploy", "missing-telemetry", "noisy-neighbour", "no-cause")
"""Scenario kinds a fixed rule from the alert cannot solve (IP-31)."""
HARD_WARMUP_S = 45.0
PAYMENTS_ERRORS = _fault("payments", FaultType.ERROR_RATE, rate=0.6)
INVENTORY_SLOW_QUERIES = _fault("inventory", FaultType.SLOW_QUERY, ms=800.0)
PAYMENTS_CAUSE = _cause(
    "payments",
    Category.APPLICATION,
    "payments returns 500 on about 60% of charges; orders fails its payment calls and "
    "returns 502, so the alert fires upstream of the fault.",
)
INVENTORY_CAUSE = _cause(
    "inventory",
    Category.DATABASE,
    "inventory's stock queries take about 800 ms more; orders waits on inventory, so the "
    "latency alert fires upstream of the fault.",
)


def _quiet(service: DemoService, *kinds: FaultType) -> list[Step]:
    return [FaultStep(kind="fault", service=service, type=kind) for kind in kinds]


def _noise_logs(service: DemoService, message: str) -> FaultStep:
    return FaultStep(
        kind="fault",
        service=service,
        type=FaultType.LOG_NOISE,
        params={"message": message, "rate": 0.5},
        noise=True,
    )


def _hard(
    kind: str,
    slug: str,
    title: str,
    injection: list[Step],
    alert: ExpectedAlert,
    cause: RootCause,
) -> Scenario:
    return Scenario(
        id=f"{kind}-{slug}",
        family=kind,
        title=title,
        injection=injection,
        expected_alert=alert,
        root_cause=cause,
        warmup_s=HARD_WARMUP_S,
    )


def hard_scenarios() -> list[Scenario]:
    """Two of each kind in ``HARD_KINDS``. Each alert fires upstream of its fault, so the
    alerting service is never the answer, and each adds something that points elsewhere."""
    orders_errors = ExpectedAlert(alertname="HighErrorRate", service="orders")
    orders_slow = ExpectedAlert(alertname="HighLatency", service="orders")
    gateway_errors = ExpectedAlert(alertname="HighErrorRate", service="gateway")
    gateway_slow = ExpectedAlert(alertname="HighLatency", service="gateway")
    deploy = CodeChangeStep(
        kind="code_change",
        service="orders",
        patch="patches/orders-prefix-order-ids.patch",
        commit_message="refactor(orders): prefix order ids",
    )
    unknowable = (
        " Its own logs and metrics are silent, so the evidence shows only that it failed, "
        "not why: the right answer is to name no cause."
    )
    return [
        _hard(
            "two-faults",
            "payments-errors-inventory-slow",
            "gateway errors while payments fails and inventory is also slow",
            [PAYMENTS_ERRORS, _fault("inventory", FaultType.LATENCY, ms=700.0)],
            gateway_errors,
            PAYMENTS_CAUSE,
        ),
        _hard(
            "two-faults",
            "inventory-slow-payments-errors",
            "gateway is slow while inventory queries crawl and payments also fails",
            [INVENTORY_SLOW_QUERIES, _fault("payments", FaultType.ERROR_RATE, rate=0.2)],
            gateway_slow,
            INVENTORY_CAUSE,
        ),
        _hard(
            "misleading-deploy",
            "orders-payments-errors",
            "orders errors right after a harmless orders deploy; payments is failing",
            [deploy, PAYMENTS_ERRORS],
            orders_errors,
            PAYMENTS_CAUSE,
        ),
        _hard(
            "misleading-deploy",
            "orders-inventory-slow",
            "orders is slow right after a harmless orders deploy; inventory queries crawl",
            [deploy, INVENTORY_SLOW_QUERIES],
            orders_slow,
            INVENTORY_CAUSE,
        ),
        _hard(
            "missing-telemetry",
            "payments-errors-no-logs",
            "orders errors while payments fails and writes no logs",
            [PAYMENTS_ERRORS, *_quiet("payments", FaultType.QUIET_LOGS)],
            orders_errors,
            PAYMENTS_CAUSE,
        ),
        _hard(
            "missing-telemetry",
            "inventory-slow-no-logs",
            "orders is slow while inventory queries crawl and inventory writes no logs",
            [INVENTORY_SLOW_QUERIES, *_quiet("inventory", FaultType.QUIET_LOGS)],
            orders_slow,
            INVENTORY_CAUSE,
        ),
        _hard(
            "noisy-neighbour",
            "orders-logs-inventory-payments-errors",
            "orders errors from payments while orders logs unrelated inventory cache errors",
            [PAYMENTS_ERRORS, _noise_logs("orders", "inventory cache stale: connection reset")],
            orders_errors,
            PAYMENTS_CAUSE,
        ),
        _hard(
            "noisy-neighbour",
            "gateway-logs-payments-inventory-slow",
            "gateway is slow from inventory while gateway logs unrelated payments token errors",
            [INVENTORY_SLOW_QUERIES, _noise_logs("gateway", "payments token refresh failed")],
            gateway_slow,
            INVENTORY_CAUSE,
        ),
        _hard(
            "no-cause",
            "payments-silent-errors",
            "orders errors while payments fails with no logs and no metrics",
            [
                PAYMENTS_ERRORS,
                *_quiet("payments", FaultType.QUIET_LOGS, FaultType.QUIET_METRICS),
            ],
            orders_errors,
            PAYMENTS_CAUSE.model_copy(
                update={
                    "expect_no_cause": True,
                    "explanation": PAYMENTS_CAUSE.explanation + unknowable,
                }
            ),
        ),
        _hard(
            "no-cause",
            "inventory-silent-latency",
            "orders is slow while inventory is slow with no logs and no metrics",
            [
                _fault("inventory", FaultType.LATENCY, ms=1500.0),
                *_quiet("inventory", FaultType.QUIET_LOGS, FaultType.QUIET_METRICS),
            ],
            orders_slow,
            _cause(
                "inventory",
                Category.APPLICATION,
                "inventory answers about 1.5 s slower; orders waits on it, so the latency alert "
                "fires upstream." + unknowable,
            ).model_copy(update={"expect_no_cause": True}),
        ),
    ]


def _slug(value: str) -> str:
    cleaned = "".join(c if c.isalnum() else "-" for c in value.lower()).strip("-")
    return cleaned or "empty"


def _noise(rng: random.Random, variant: Variant) -> FaultStep | None:
    if rng.random() >= NOISE_SHARE:
        return None
    root = variant.cause.service
    unrelated = {root, *variant.cause.acceptable_services}
    # Never on the root service or one the ground truth also accepts.
    others = [s for s in SERVICES if s not in unrelated]
    kind, params = NOISE[rng.randrange(len(NOISE))]
    return FaultStep(kind="fault", service=rng.choice(others), type=kind, params=params, noise=True)


def generate(seed: int = SEED, base: Catalog | None = None) -> Catalog:
    """The base scenarios followed by every templated variant, timing and noise seeded."""
    rng = random.Random(seed)  # noqa: S311 - reproducible labels, not security
    scenarios = list((base or load_catalog(CATALOG_PATH)).scenarios)
    for variant in variants():
        warmup = WARMUPS_S[rng.randrange(len(WARMUPS_S))]
        noise = _noise(rng, variant)
        steps: list[Step] = [variant.step]
        title = variant.title
        slug = f"{variant.family}-{variant.slug}-w{round(warmup)}"
        if noise is not None:
            steps.append(noise)
            title += f", with mild {noise.type.value.replace('_', ' ')} on {noise.service}"
            slug += "-noisy"
        scenarios.append(
            Scenario(
                id=slug,
                title=title,
                injection=steps,
                expected_alert=variant.alert,
                root_cause=variant.cause,
                family=variant.family,
                warmup_s=warmup,
            )
        )
    # Diagnose the caller's symptom, never the faulting service's own alert.
    paths: tuple[tuple[DemoService, DemoService], ...] = (
        *CALLS,
        ("gateway", "payments"),
        ("gateway", "inventory"),
    )
    for caller, root in paths:
        for variant in variants():
            if variant.cause.service != root or variant.family not in {
                "error-rate",
                "latency",
                "slow-query",
            }:
                continue
            if not variant.slug.endswith(("-r60", "-700ms", "-800ms")):
                continue
            scenarios.append(
                Scenario(
                    id=f"cascade-{caller}-{variant.family}-{root}",
                    family="cascade",
                    warmup_s=45,
                    title=(
                        f"{caller} reports {variant.alert.alertname} after a "
                        f"{variant.family} fault in {root}"
                    ),
                    injection=[variant.step],
                    expected_alert=ExpectedAlert(alertname=variant.alert.alertname, service=caller),
                    root_cause=variant.cause,
                )
            )
    scenarios += hard_scenarios()
    return Catalog(version=1, scenarios=scenarios)


HELD_OUT_FAULTS = frozenset({FaultType.LATENCY})
"""Fault types held out of every subset used to tune prompts or weights (IP-31): a scenario
whose root cause is one of them belongs to the held-out set only."""
HELD_OUT_NAME = "subsets/held-out.txt"
"""Written next to the catalog: ``benchmark/subsets/held-out.txt`` by default."""


def root_faults(scenario: Scenario) -> frozenset[FaultType]:
    """The fault types injected into the root-cause service (noise excluded)."""
    return frozenset(
        step.type
        for step in scenario.injection
        if isinstance(step, FaultStep)
        and not step.noise
        and step.service == scenario.root_cause.service
    )


def held_out(catalog: Catalog) -> list[str]:
    """Ids of every scenario whose root cause is a held-out fault type, in catalog order."""
    return [s.id for s in catalog.scenarios if root_faults(s) & HELD_OUT_FAULTS]


def render_held_out(catalog: Catalog) -> str:
    kinds = ", ".join(sorted(HELD_OUT_FAULTS))
    return (
        f"# Held out (IP-31): every scenario whose root cause is a {kinds} fault. Generated by\n"
        "# `make bench-generate`. Keep these out of the subsets used to tune prompts and\n"
        "# ranking weights (nightly.txt); run them to see how a change does on unseen faults.\n"
        + "".join(f"{i}\n" for i in held_out(catalog))
    )


HEADER = (
    "# Generated by `make bench-generate` (benchmark/generate.py) from faults.yaml and the\n"
    "# templates in generate.py. Do not edit by hand: change the templates and regenerate.\n"
)


def render(catalog: Catalog) -> str:
    """The catalog as YAML, without defaults, in a stable order."""
    data = catalog.model_dump(mode="json", exclude_defaults=True)
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    return HEADER + body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=BENCHMARK_PATH)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--check", action="store_true", help="fail if the file is out of date")
    args = parser.parse_args(argv)
    catalog = generate(args.seed)
    held_out_path = args.out.parent / HELD_OUT_NAME
    outputs = {args.out: render(catalog), held_out_path: render_held_out(catalog)}
    if args.check:
        stale = [p for p, text in outputs.items() if _read(p) != text]
        for path in stale:
            print(f"{path} is out of date: run make bench-generate", file=sys.stderr)
        return 1 if stale else 0
    for path, text in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    print(f"wrote {len(catalog.scenarios)} scenarios to {args.out} and {held_out_path}")
    return 0


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


if __name__ == "__main__":
    raise SystemExit(main())

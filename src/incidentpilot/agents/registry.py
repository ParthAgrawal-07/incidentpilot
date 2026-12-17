"""AgentRegistry: which handler runs each step action. The scheduler takes ``handlers()``."""

from __future__ import annotations

from collections.abc import Mapping

from incidentpilot.agents.base import AgentDeps, InvestigatorAgent
from incidentpilot.agents.code import CodeAgent
from incidentpilot.agents.critic import CriticAgent
from incidentpilot.agents.fix import FixAgent
from incidentpilot.agents.logs import LogsAgent
from incidentpilot.agents.metrics import MetricsAgent
from incidentpilot.orchestrator.context import StepHandler

INVESTIGATORS: tuple[type[InvestigatorAgent], ...] = (LogsAgent, MetricsAgent, CodeAgent)
"""One agent per StepKind the planner can plan."""


class AgentRegistry:
    """Step action -> handler. An action can be registered once."""

    def __init__(self) -> None:
        self._handlers: dict[str, StepHandler] = {}

    def register(self, action: str, handler: StepHandler) -> None:
        if action in self._handlers:
            msg = f"a handler for {action!r} is already registered"
            raise ValueError(msg)
        self._handlers[action] = handler

    def register_agent(self, agent: InvestigatorAgent) -> None:
        self.register(agent.action, agent)

    @property
    def actions(self) -> frozenset[str]:
        return frozenset(self._handlers)

    def handlers(self) -> Mapping[str, StepHandler]:
        """A copy, so the scheduler cannot change the registry."""
        return dict(self._handlers)


def investigator_registry(deps: AgentDeps) -> AgentRegistry:
    """A registry with the logs, metrics and code agents, sharing ``deps``."""
    registry = AgentRegistry()
    for agent_type in INVESTIGATORS:
        registry.register_agent(agent_type(deps))
    return registry


def agent_registry(deps: AgentDeps, fix: FixAgent | None = None) -> AgentRegistry:
    """Every agent a planned run can use: the investigators, the critic and, when ``fix`` is
    given, the fix agent (the critic then adds a fix step for code-caused incidents)."""
    registry = investigator_registry(deps)
    critic = CriticAgent(deps, propose_fix=fix is not None)
    registry.register(critic.action, critic)
    if fix is not None:
        registry.register(fix.action, fix)
    return registry

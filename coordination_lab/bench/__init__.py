"""CoupledBench-Mini benchmark suite for evaluating agent coordination."""

from .backends import AgentProfile, LiveOpenAICompatibleBackend, PROFILES
from .runners import TrialMetrics, run_trial
from .tasks import ALL_COUPLED_TASKS, UNCOUPLED_CONTROL_TASK, TaskSpec

__all__ = [
    "ALL_COUPLED_TASKS",
    "AgentProfile",
    "LiveOpenAICompatibleBackend",
    "PROFILES",
    "TaskSpec",
    "TrialMetrics",
    "UNCOUPLED_CONTROL_TASK",
    "run_trial",
]

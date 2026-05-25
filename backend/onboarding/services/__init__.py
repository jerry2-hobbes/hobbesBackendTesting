"""
Onboarding service package.

Keep package imports lazy to avoid circular dependencies between onboarding and
knowledge services during module import.
"""

from importlib import import_module

__all__ = [
    "OnboardingVideoProcessor",
    "InterviewPlannerService",
    "AdaptiveInterviewEngine",
    "InterviewerService",
    "UrlContentExtractor",
    "InterviewSummaryService",
]


_MODULE_BY_NAME = {
    "OnboardingVideoProcessor": ".video_processor",
    "InterviewPlannerService": ".interview_planner_service",
    "AdaptiveInterviewEngine": ".interview_engine",
    "InterviewerService": ".interviewer_service",
    "UrlContentExtractor": ".url_extractor",
    "InterviewSummaryService": ".summary_service",
}


def __getattr__(name: str):
    module_name = _MODULE_BY_NAME.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name, __name__)
    return getattr(module, name)

"""The ordered research pipeline. Later milestones append analysis and reporting steps."""

from app.research.analyze import analyze_step
from app.research.collect import collect_step
from app.research.pipeline import Step, social_step, website_step

DEFAULT_STEPS: list[Step] = [
    ("website", website_step),
    ("social", social_step),
    ("collect", collect_step),
    ("analyze", analyze_step),
]

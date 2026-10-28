"""The ordered research pipeline. Later milestones append analysis and reporting steps."""

from app.reports.generate import report_step
from app.research.analyze import analyze_step
from app.research.collect import collect_step
from app.research.pipeline import Step, crawl_step, social_step, website_step
from app.research.priority import priority_step

DEFAULT_STEPS: list[Step] = [
    ("website", website_step),
    ("crawl", crawl_step),
    ("social", social_step),
    ("collect", collect_step),
    ("analyze", analyze_step),
    ("report", report_step),
    ("priority", priority_step),
]

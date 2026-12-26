"""Fixed IPC endpoint used by the local coordinator, never by the model."""

import json
import logging
from django.core.management.base import BaseCommand
from dictionary import intelligent_jobs as jobs


class Command(BaseCommand):
    help = "Advance one queued review stage"

    def add_arguments(self, parser):
        parser.add_argument("uid")
        parser.add_argument("event", choices=("start", "done", "failed"))

    def handle(self, uid, event, **kwargs):
        try:
            result = jobs.step(uid, event)
        except Exception as exc:
            logging.exception("Review job %s paused", uid)
            detail = (
                str(exc)[:280]
                if isinstance(exc, ValueError)
                else "Processing paused. Check the runner log."
            )
            jobs.failure(uid, detail)
            result = {}
        self.stdout.write(json.dumps(result))

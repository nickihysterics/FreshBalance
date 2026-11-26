import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def sample_heartbeat() -> bool:
    logger.info("Celery heartbeat task executed.")
    return True
